"""HOA commercial outreach V2 (brief 2026-12-19 §5-7): campaigns, preview,
batches, send gates, daily caps, risk pause, replies and qualification.
Separate from every residential sequence: its own tables, switches,
campaign ids and sender. Sequence A/B never read or write any of this.

Nothing goes out unless ALL of these hold, checked again at the moment of
sending:
  1. hoa_campaign_on = 1, hoa_sender_on = 1, hoa_dry_run = 0 (they start
     0, 0, 1), and no risk pause is set;
  2. a real sender is plugged in (this build ships a disabled placeholder);
  3. the sender identity is complete and confirmed by a person (from
     address, postal address, unsubscribe link, SPF/DKIM/DMARC, provider
     terms, reply/bounce routing, links and phone);
  4. the contact is still screened "eligible", is in a batch Alan approved
     (the pilot: reviewed one by one), and is not suppressed;
  5. the enrollment is active (any reply, out-of-office, opt-out, bounce,
     complaint, referral or opportunity stops it), the company's one
     conversation lock is this contact's, and it is a Houston business day
     between 9 AM and 4 PM;
  6. the day's first-touch and total caps (follow-ups count) have room,
     sends are spaced apart, and nobody gets two emails in one day;
  7. every merge field resolved.
A retry can never send twice: each step has one row with a unique key, and
a send claims it atomically first. Failed sends are never retried by
themselves.
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from database import SystemConfig
from hoa_models import (
    HoaAssociation, HoaBatch, HoaBatchMember, HoaContact, HoaContactLink, HoaDailySnapshot, HoaEnrollment,
    HoaInboundEvent, HoaMgmtOrg, HoaOpportunity, HoaOutreachEvent, HoaSourceRecord, HoaSuppression, HoaTask,
)
from services import hoa_eligibility as el
from services.hoa_eligibility import BLOCKING_MARKERS, audit  # noqa: F401  (re-exported)

HOUSTON = ZoneInfo("America/Chicago")
SEND_START = time(9, 0)
SEND_END = time(16, 0)   # last start; nothing after 4 PM Houston

# ── Approved constants (brief V2 §6). Confirm at launch. ─────────────────

WEBSITE_URL = "https://sterlingfencetx.com/"
HOA_PAGE_URL = "https://sterlingfencetx.com/services/hoa-fence-staining"
GOOGLE_REVIEWS_URL = "https://www.google.com/maps?cid=4994853415791133994"
APPROVED_LINKS = (HOA_PAGE_URL, GOOGLE_REVIEWS_URL, WEBSITE_URL)
BUSINESS_PHONE = "(832) 334-6528"
CASE_STUDY_DEFAULT = "a large, phased community fence restoration project"
CASE_STUDY_APPROVED = "a 3.6-mile community fence project at Woodridge Forest"
PROPOSED_SENDER = {"from_name": "Alan Bonner | Sterling Fence Staining", "from_email": "hoa@sterlingfencetx.com",
                   "status": "proposed only: not created, not verified"}

# ── Switches ─────────────────────────────────────────────────────────────

CAMPAIGN_ON = "hoa_campaign_on"
SENDER_ON = "hoa_sender_on"
DRY_RUN = "hoa_dry_run"
PILOT_CAP = "hoa_pilot_cap"
IDENTITY = "hoa_sender_identity"
RAMP_PHASE = "hoa_ramp_phase"
PROVIDER_DAILY_LIMIT = "hoa_provider_daily_limit"
MIN_GAP_SECONDS = "hoa_min_gap_seconds"
PAUSE_REASON = "hoa_pause_reason"
CASE_STUDY_OK = "hoa_case_study_approved"
BATCH_MAX = "hoa_batch_max"
DISCOVERY_SOURCES = "hoa_discovery_sources"
DEFAULTS = {CAMPAIGN_ON: "0", SENDER_ON: "0", DRY_RUN: "1", PILOT_CAP: "15", IDENTITY: "{}",
            RAMP_PHASE: "pilot", PROVIDER_DAILY_LIMIT: "0", MIN_GAP_SECONDS: "300", PAUSE_REASON: "",
            CASE_STUDY_OK: "0", BATCH_MAX: "25", DISCOVERY_SOURCES: "[]"}

# Conservative proposed caps (brief V2 §7). Not permission, not a delivery
# promise; a smaller provider limit always wins. Never ramps by itself.
RAMP = {
    "pilot": {"label": "Week 1 / approved pilot", "first": 5, "total": 10},
    "week2": {"label": "Week 2", "first": 10, "total": 30},
    "weeks3_4": {"label": "Weeks 3-4", "first": 15, "total": 60},
    "month2": {"label": "Month 2+ (low end)", "first": 20, "total": 80},
    "month2_plus": {"label": "Month 2+ (high end)", "first": 25, "total": 100},
}

IDENTITY_FIELDS = ("from_name", "from_email", "valid_company_postal_address", "working_unsubscribe_link",
                   "domain_auth_confirmed_by", "provider_terms_checked_by", "reply_and_bounce_routing_confirmed_by",
                   "links_and_phone_confirmed_by", "verified_business_phone", "verified_business_website")
# Phone and website have approved defaults; everything else must be filled
# and confirmed by a person.
IDENTITY_DEFAULTS = {"verified_business_phone": BUSINESS_PHONE, "verified_business_website": WEBSITE_URL}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _cfg(db, key: str) -> str:
    row = db.get(SystemConfig, key)
    return row.value if row is not None and row.value is not None else DEFAULTS[key]


def set_cfg(db, key: str, value: str, *, by: str = "system", commit: bool = True) -> None:
    if key not in DEFAULTS:
        raise ValueError(key)
    row = db.get(SystemConfig, key)
    if row is None:
        db.add(SystemConfig(key=key, value=value, updated_at=now_iso()))
    else:
        row.value, row.updated_at = value, now_iso()
    audit(db, by, "set_switch", key, value=value if key != IDENTITY else "(identity updated)")
    if commit:
        db.commit()


def identity(db) -> dict:
    try:
        d = json.loads(_cfg(db, IDENTITY) or "{}")
    except ValueError:
        d = {}
    return {k: ((d.get(k) or "").strip() or IDENTITY_DEFAULTS.get(k, "")) for k in IDENTITY_FIELDS}


def identity_missing(db) -> list[str]:
    return [k for k, v in identity(db).items() if not v]


def daily_caps(db) -> dict:
    phase = _cfg(db, RAMP_PHASE)
    cap = dict(RAMP.get(phase, RAMP["pilot"]))
    try:
        lim = int(_cfg(db, PROVIDER_DAILY_LIMIT) or 0)
    except ValueError:
        lim = 0
    if lim > 0:
        cap["total"] = min(cap["total"], lim)
        cap["first"] = min(cap["first"], cap["total"])
    return {"phase": phase if phase in RAMP else "pilot", **cap, "provider_limit": lim}


def switches(db) -> dict:
    t = get_transport()
    return {
        "campaign_on": _cfg(db, CAMPAIGN_ON) == "1",
        "sender_on": _cfg(db, SENDER_ON) == "1",
        "dry_run": _cfg(db, DRY_RUN) != "0",
        "pilot_cap": int(_cfg(db, PILOT_CAP) or 15),
        "batch_max": int(_cfg(db, BATCH_MAX) or 25),
        "transport": t.name,
        "transport_ready": t.configured,
        "identity": identity(db),
        "identity_missing": identity_missing(db),
        "proposed_sender": PROPOSED_SENDER,
        "caps": daily_caps(db),
        "ramp": RAMP,
        "min_gap_seconds": int(_cfg(db, MIN_GAP_SECONDS) or 0),
        "pause_reason": _cfg(db, PAUSE_REASON),
        "case_study_approved": _cfg(db, CASE_STUDY_OK) == "1",
        "case_study_text": case_study_text(db),
        "discovery_sources": json.loads(_cfg(db, DISCOVERY_SOURCES) or "[]"),
        "approved_links": list(APPROVED_LINKS),
    }


def global_blocks(db) -> list[str]:
    sw = switches(db)
    out = []
    if sw["pause_reason"]:
        out.append(f"paused: {sw['pause_reason']}")
    if not sw["campaign_on"]:
        out.append("HOA campaign switch is off")
    if not sw["sender_on"]:
        out.append("HOA sender switch is off")
    if sw["dry_run"]:
        out.append("dry run is on")
    if not sw["transport_ready"]:
        out.append("no sender configured (provider and domain not approved yet)")
    if sw["identity_missing"]:
        out.append("sender identity incomplete: " + ", ".join(sw["identity_missing"]))
    return out


# ── Transport (who actually sends) ───────────────────────────────────────

class TransportError(Exception):
    """kind: auth | rejected | policy | temporary. The first three pause everything."""
    def __init__(self, msg: str, kind: str = "temporary"):
        super().__init__(msg)
        self.kind = kind


class DisabledTransport:
    """The only transport this build ships. A real one (a verified sending
    domain on an approved provider, with bounce/complaint/reply webhooks) is
    plugged in only after Alan approves it."""
    name = "none"
    configured = False

    def send(self, *, to: str, subject: str, body: str, headers: dict) -> str:  # pragma: no cover - never reached
        raise TransportError("No HOA sender is configured", "policy")


class MockTransport:
    """Tests only: remembers what it would have sent."""
    name = "mock"
    configured = True

    def __init__(self, fail: str = ""):
        self.sent: list[dict] = []
        self.fail = fail

    def send(self, *, to: str, subject: str, body: str, headers: dict) -> str:
        if self.fail:
            raise TransportError("mock failure", self.fail)
        self.sent.append({"to": to, "subject": subject, "body": body, "headers": headers})
        return f"mock-{len(self.sent)}"


_TRANSPORT = DisabledTransport()


def get_transport():
    return _TRANSPORT


# ── Campaigns (V2 text, verbatim from the brief) ─────────────────────────

CAMPAIGN_VERSION = "2026-12-19.v2"

FOOTER = (
    "Alan Bonner\n"
    "Owner | Sterling Fence Staining\n"
    "{{verified_business_phone}} | {{verified_business_website}}\n"
    "{{valid_company_postal_address}}\n"
    "Commercial outreach from Sterling Fence Staining. If you'd prefer not to receive further emails, "
    "reply unsubscribe or use {{working_unsubscribe_link}}."
)

CAMPAIGNS: dict[str, dict] = {
    "A_community_manager": {
        "label": "Campaign A: HOA / community manager",
        "steps": [
            (1, "Fence maintenance at {{hoa_name}}",
             "Hi {{first_name_or_team}},\n\n"
             "My name is Alan, owner of Sterling Fence Staining here in Houston.\n\n"
             "We help HOAs restore community fences through professional cleaning, staining and wood repairs, "
             "helping extend the life of existing fences without the expense of unnecessary replacement. Our own "
             "crews handle the work.\n\n"
             "Here's an example of our HOA work:\n"
             f"{HOA_PAGE_URL}\n\n"
             "Does your community maintain any wooden perimeter or common-area fencing that may need cleaning, "
             "staining or repairs in 2027?"),
            (5, "A little more about Sterling",
             "Hi {{first_name_or_team}},\n\n"
             "I know choosing a contractor for your community is a big decision, especially when you're "
             "responsible for residents' experiences and the HOA's budget.\n\n"
             "I wanted to share our Google reviews so you can see what our previous customers have to say about "
             "our work, along with photos of completed projects.\n\n"
             f"{GOOGLE_REVIEWS_URL}\n\n"
             "We handle cleaning, repairs and staining ourselves, so your community only has to coordinate with "
             "one contractor.\n\n"
             "Happy to help whenever your next fence maintenance project comes up."),
            (12, "Restoring before replacing",
             "Hi {{first_name_or_team}},\n\n"
             "One thing we often see with community fences is that sections which appear to need replacement can "
             "sometimes be restored instead.\n\n"
             "We can help your board identify:\n\n"
             "- Sections that can be restored.\n"
             "- Pickets, posts and other components that need repairs.\n"
             "- Areas that should be prioritized.\n"
             "- Options for completing work in phases to accommodate your budget.\n\n"
             "We're currently taking this approach on {{approved_hoa_case_study_text}}.\n\n"
             "I'd be happy to put together a complimentary assessment and proposal that you can present to your "
             "board."),
            (24, "A resource for your next HOA project",
             "Hi {{first_name_or_team}},\n\n"
             "Even if fence maintenance isn't on your immediate agenda, I'd love for Sterling to be a resource "
             "whenever your community starts planning its next project.\n\n"
             "Whether you need budget estimates, a second opinion, fence repairs or a complete restoration, we're "
             "happy to help.\n\n"
             "You can also explore our previous work here:\n"
             f"{WEBSITE_URL}\n\n"
             "Are you the best person to contact regarding community fence maintenance?"),
        ],
    },
    "B_mgmt_company": {
        "label": "Campaign B: management company partnership",
        "steps": [
            (1, "Houston HOA fence maintenance vendor",
             "Hi {{first_name_or_team}},\n\n"
             "I'm Alan, owner of Sterling Fence Staining. We specialize in cleaning, staining and repairing wooden "
             "HOA fencing across Greater Houston using our own crews.\n\n"
             "Our HOA project examples are here:\n"
             f"{HOA_PAGE_URL}\n\n"
             "Who would be the best person on your team to speak with about vendor approval and upcoming fence "
             "maintenance projects for your communities?"),
            (5, "A little more about Sterling",
             "Hi {{first_name_or_team}},\n\n"
             "We handle cleaning, staining and scoped repairs ourselves so community managers only have to "
             "coordinate with one contractor. Here's what our previous customers have to say:\n"
             f"{GOOGLE_REVIEWS_URL}\n\n"
             "Is there an approved vendor process we should follow to be considered for future work?"),
            (12, "Helping your HOA boards plan fence maintenance",
             "Hi {{first_name_or_team}},\n\n"
             "Rather than replacing a weathered wood fence prematurely, boards can often prioritize repairs and "
             "restore sound sections. We can document conditions and prepare phased, itemized proposals to help "
             "with budgeting.\n\n"
             "We're currently taking this approach on {{approved_hoa_case_study_text}}.\n\n"
             "Would a complimentary fence assessment be useful for any of the communities you manage?"),
            (24, "A resource for your communities",
             "Hi {{first_name_or_team}},\n\n"
             "Even if fence maintenance isn't an immediate priority, we'd love to be considered whenever a "
             "community you manage needs cleaning, staining or wood repairs.\n\n"
             "Our previous work is here:\n"
             f"{WEBSITE_URL}\n\n"
             "Would it make sense to connect before your next bidding or budget cycle?"),
        ],
    },
}
STEP_DAYS = (1, 5, 12, 24)
_FIELD_RE = re.compile(r"\{\{\s*([a-z_]+)\s*\}\}")
_LEGAL_SUFFIX_RE = re.compile(r",?\s*\b(inc|incorporated|corp|corporation|llc)\b\.?$", re.I)


def case_study_text(db) -> str:
    return CASE_STUDY_APPROVED if _cfg(db, CASE_STUDY_OK) == "1" else CASE_STUDY_DEFAULT


def hoa_display_name(a: HoaAssociation | None) -> str:
    if a is None:
        return ""
    if (a.display_name or "").strip():
        return a.display_name.strip()
    return _LEGAL_SUFFIX_RE.sub("", (a.legal_name or "").strip()).strip(" ,")


def merge_values(db, contact: HoaContact, association: HoaAssociation | None, org: HoaMgmtOrg | None) -> dict:
    ident = identity(db)
    company = ((org.name if org else "") or hoa_display_name(association) or "").strip()
    first = (contact.first_name or "").strip()
    if contact.mailbox_kind != "named_person":
        first = ""   # a role inbox gets "Hi <company> team", never a guessed name
    return {
        "hoa_name": hoa_display_name(association),
        "first_name_or_team": first or (f"{company} team" if company else ""),
        "company": company,
        "approved_hoa_case_study_text": case_study_text(db),
        "verified_business_phone": ident["verified_business_phone"],
        "verified_business_website": ident["verified_business_website"],
        "valid_company_postal_address": ident["valid_company_postal_address"],
        "working_unsubscribe_link": ident["working_unsubscribe_link"],
    }


def render(template: str, values: dict) -> tuple[str, list[str]]:
    """Fill {{fields}}. Returns the text and every field left unresolved
    (missing or blank): a message with any of those never goes."""
    missing: list[str] = []

    def sub(m):
        v = (values.get(m.group(1)) or "").strip()
        if not v:
            missing.append(m.group(1))
            return m.group(0)
        return v

    return _FIELD_RE.sub(sub, template), sorted(set(missing))


def compose(db, custom: tuple[str, str] | None, contact, association, org, campaign_key: str, step: int) -> dict:
    steps = {d: (s, b) for d, s, b in CAMPAIGNS[campaign_key]["steps"]}
    subj_t, body_t = steps[step]
    if step == 1 and custom and custom[0] and custom[1]:
        subj_t, body_t = custom
    values = merge_values(db, contact, association, org)
    subject, m1 = render(subj_t, values)
    body, m2 = render(body_t + "\n\n" + FOOTER, values)
    return {"subject": subject, "body": body, "unresolved": sorted(set(m1 + m2))}


# ── Houston business days ────────────────────────────────────────────────

def _nth_weekday(y: int, m: int, weekday: int, n: int) -> date:
    d = date(y, m, 1)
    d += timedelta(days=(weekday - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def _last_weekday(y: int, m: int, weekday: int) -> date:
    d = date(y, m + 1, 1) - timedelta(days=1) if m < 12 else date(y, 12, 31)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def _observed(d: date) -> date:
    return d - timedelta(days=1) if d.weekday() == 5 else d + timedelta(days=1) if d.weekday() == 6 else d


def holidays(y: int) -> set[date]:
    """US federal holidays (observed) plus the day after Thanksgiving and
    Christmas Eve: offices that manage HOAs are mostly closed."""
    thanksgiving = _nth_weekday(y, 11, 3, 4)
    return {
        _observed(date(y, 1, 1)), _nth_weekday(y, 1, 0, 3), _nth_weekday(y, 2, 0, 3), _last_weekday(y, 5, 0),
        _observed(date(y, 6, 19)), _observed(date(y, 7, 4)), _nth_weekday(y, 9, 0, 1), _nth_weekday(y, 10, 0, 2),
        _observed(date(y, 11, 11)), thanksgiving, thanksgiving + timedelta(days=1),
        date(y, 12, 24), _observed(date(y, 12, 25)), _observed(date(y + 1, 1, 1)),
    }


def is_business_day(d: date) -> bool:
    return d.weekday() < 5 and d not in holidays(d.year)


def next_send_slot(at: datetime) -> datetime:
    """The first Houston business-hour moment at or after `at` (UTC out)."""
    local = at.astimezone(HOUSTON)
    for _ in range(30):
        d = local.date()
        if is_business_day(d):
            if local.time() < SEND_START:
                return datetime.combine(d, SEND_START, HOUSTON).astimezone(timezone.utc)
            if local.time() <= SEND_END:
                return local.astimezone(timezone.utc)
        local = datetime.combine(d + timedelta(days=1), SEND_START, HOUSTON)
    raise RuntimeError("no business day in 30 days")


def plan_schedule(start: datetime) -> dict[int, datetime]:
    """Day 1 = the first business slot from `start`; day N = at least (N - M)
    days after the step before it (day M), moved to a business day. Deferring
    one step never squeezes the next one closer to it."""
    out = {1: next_send_slot(start)}
    for prev, n in zip(STEP_DAYS, STEP_DAYS[1:]):
        out[n] = next_send_slot(out[prev] + timedelta(days=n - prev))
    return out


def _respace(db, e: HoaEnrollment, sent_step: int, sent_at: datetime) -> None:
    """After a step actually goes (maybe late), push later steps so each keeps
    its minimum gap from the one before."""
    prev_day, prev_at = sent_step, sent_at
    for ev in (db.query(HoaOutreachEvent).filter(HoaOutreachEvent.enrollment_id == e.id,
                                                 HoaOutreachEvent.status == "scheduled",
                                                 HoaOutreachEvent.step > sent_step)
               .order_by(HoaOutreachEvent.step).all()):
        earliest = next_send_slot(prev_at + timedelta(days=ev.step - prev_day))
        cur = datetime.fromisoformat(ev.scheduled_for)
        if cur < earliest:
            ev.scheduled_for, ev.updated_at = earliest.isoformat(), now_iso()
            cur = earliest
        prev_day, prev_at = ev.step, cur


# ── Gates ────────────────────────────────────────────────────────────────

class Blocked(Exception):
    def __init__(self, reasons: list[str]):
        super().__init__("; ".join(reasons))
        self.reasons = reasons


def is_suppressed(db, email_norm: str | None) -> bool:
    return bool(email_norm) and db.get(HoaSuppression, email_norm) is not None


def _label(code: str) -> str:
    return el.REASONS.get(code) or el.COMMUNITY_REASONS.get(code) or code.replace("_", " ")


def contact_blocks(db, c: HoaContact, *, association: HoaAssociation | None = None,
                   campaign_key: str = "", need_approval: bool = True) -> list[str]:
    """Live screening + approval: why this contact can't be sent to now."""
    r = el.classify(db, c)
    out = [_label(x) for x in r["reasons"]]
    if campaign_key == "A_community_manager":
        if association is None:
            out.append("Campaign A needs a community")
        else:
            out += [f"community held: {_label(x)}" for x in el.association_holds(association, el._open_opps(db)[0])]
    if need_approval and not c.send_approved:
        out.append("not in an approved batch")
    return out


def association_blocks(a: HoaAssociation | None) -> list[str]:
    if a is None:
        return ["no association"]
    return [_label(x) for x in el.association_holds(a)]


# ── Batches: pilot (reviewed one by one) and expansion ───────────────────

def _active_conversation_keys(db) -> tuple[set[str], set[str], set[str]]:
    """Contacts, orgs and (org, person name) already in or queued for a conversation."""
    contacts, orgs, people = set(), set(), set()
    active = db.query(HoaEnrollment).filter(HoaEnrollment.status.in_(("active", "paused"))).all()
    queued = (db.query(HoaBatchMember).join(HoaBatch, HoaBatch.id == HoaBatchMember.batch_id)
              .filter(HoaBatch.status.in_(("draft", "approved")), HoaBatchMember.review_status != "rejected").all())
    for cid in [e.contact_id for e in active] + [m.contact_id for m in queued]:
        c = db.get(HoaContact, cid)
        if c is None:
            continue
        contacts.add(c.id)
        if c.org_id:
            o = db.get(HoaMgmtOrg, c.org_id)
            if o is not None and not o.independent_managers_ok:
                orgs.add(c.org_id)
            if c.name:
                people.add((c.org_id, c.name.strip().lower()))
    return contacts, orgs, people


def build_batch(db, kind: str, *, by: str, size: int | None = None) -> HoaBatch:
    """Fill a batch from screened-eligible contacts. One per company (unless
    Alan approved separate managers), one per person, nobody contacted
    before, nobody already queued. Writes a DRAFT: nothing is approved."""
    if kind not in ("pilot", "expansion"):
        raise Blocked(["unknown batch kind"])
    sw = switches(db)
    if kind == "pilot":
        if db.query(HoaBatch).filter(HoaBatch.kind == "pilot", HoaBatch.status != "cancelled").first():
            raise Blocked(["there is already a pilot batch"])
        limit = min(size or sw["pilot_cap"], sw["pilot_cap"], 15)
    else:
        if not db.query(HoaBatch).filter(HoaBatch.kind == "pilot", HoaBatch.status == "enrolled").first():
            raise Blocked(["the pilot has to be approved and enrolled first"])
        limit = min(size or sw["batch_max"], sw["batch_max"])
    el.screen_all(db, by=by)
    contacts_busy, orgs_busy, people_busy = _active_conversation_keys(db)
    ever = {e.contact_id for e in db.query(HoaEnrollment)}
    assoc = {a.id: a for a in db.query(HoaAssociation).filter(HoaAssociation.status == "eligible")}
    cands = db.query(HoaContact).filter(HoaContact.eligibility == "eligible").all()

    def rank(c):
        a = assoc.get(c.best_association_id)
        return (el.TIER_RANK.get(a.tier if a else "", 3), el.PRIORITY_RANK.get(a.priority if a else "", 5),
                0 if c.channel_purpose == "named_professional" else 1, c.name or c.email)

    b = HoaBatch(id=str(uuid.uuid4()), kind=kind, status="draft", size_limit=limit, created_by=by, created_at=now_iso())
    db.add(b)
    picked = 0
    for c in sorted(cands, key=rank):
        if picked >= limit:
            break
        if c.id in contacts_busy or c.id in ever:
            continue
        if c.org_id and c.org_id in orgs_busy:
            continue
        if c.org_id and c.name and (c.org_id, c.name.strip().lower()) in people_busy:
            continue
        campaign = c.suggested_campaign or "A_community_manager"
        aid = c.best_association_id if campaign == "A_community_manager" else ""
        if campaign == "A_community_manager" and not aid:
            continue
        db.add(HoaBatchMember(id=str(uuid.uuid4()), batch_id=b.id, contact_id=c.id, association_id=aid,
                              campaign_key=campaign, review_status="pending", created_at=now_iso()))
        picked += 1
        contacts_busy.add(c.id)
        if c.org_id:
            o = db.get(HoaMgmtOrg, c.org_id)
            if o is not None and not o.independent_managers_ok:
                orgs_busy.add(c.org_id)
            if c.name:
                people_busy.add((c.org_id, c.name.strip().lower()))
    b.notes = f"{picked} picked from {len(cands)} eligible"
    audit(db, by, "build_batch", b.id, kind=kind, picked=picked, eligible=len(cands), limit=limit)
    db.commit()
    return b


def review_member(db, member_id: str, *, by: str, ok: bool, note: str = "",
                  custom_subject_1: str = "", custom_body_1: str = "") -> HoaBatchMember:
    m = db.get(HoaBatchMember, member_id)
    if m is None:
        raise Blocked(["no such batch member"])
    b = db.get(HoaBatch, m.batch_id)
    if b is None or b.status != "draft":
        raise Blocked(["this batch is no longer a draft"])
    m.review_status, m.reviewed_by, m.reviewed_at, m.review_note = ("ok" if ok else "rejected"), by, now_iso(), note
    if custom_subject_1 or custom_body_1:
        if not (custom_subject_1 and custom_body_1):
            raise Blocked(["a custom first email needs both a subject and a body"])
        m.custom_subject_1, m.custom_body_1 = custom_subject_1, custom_body_1
    audit(db, by, "review_member", m.contact_id, batch=b.id, ok=ok, note=note)
    db.commit()
    return m


def approve_batch(db, batch_id: str, *, by: str) -> HoaBatch:
    """Alan's explicit approval of the whole audience. The pilot needs every
    member reviewed; nobody still screened out can be in it."""
    b = db.get(HoaBatch, batch_id)
    if b is None or b.status != "draft":
        raise Blocked(["batch is not a draft"])
    members = db.query(HoaBatchMember).filter(HoaBatchMember.batch_id == b.id).all()
    keep = [m for m in members if m.review_status != "rejected"]
    reasons = []
    if not keep:
        reasons.append("the batch is empty")
    if b.kind == "pilot":
        if [m for m in keep if m.review_status != "ok"]:
            reasons.append("every pilot contact has to be reviewed one by one first")
        if len(keep) > 15:
            reasons.append("a pilot is at most 15 contacts")
    for m in keep:
        c = db.get(HoaContact, m.contact_id)
        a = db.get(HoaAssociation, m.association_id) if m.association_id else None
        bl = contact_blocks(db, c, association=a, campaign_key=m.campaign_key, need_approval=False) if c else ["contact gone"]
        if bl:
            reasons.append(f"{c.email if c else m.contact_id}: " + "; ".join(bl))
    if reasons:
        raise Blocked(reasons)
    ts = now_iso()
    b.status, b.approved_by, b.approved_at = "approved", by, ts
    for m in keep:
        c = db.get(HoaContact, m.contact_id)
        c.send_approved, c.approved_by, c.approved_at = 1, by, ts
        if m.association_id:
            a = db.get(HoaAssociation, m.association_id)
            if a is not None and a.status in el.EARLY_STAGES:
                a.status = "approved_batch"
    audit(db, by, "approve_batch", b.id, kind=b.kind, contacts=len(keep))
    db.commit()
    return b


def enroll_batch(db, batch_id: str, *, by: str, start: datetime | None = None) -> dict:
    """Plan the four steps for each approved member. Only plans: the sender
    and the switches decide whether anything ever goes."""
    b = db.get(HoaBatch, batch_id)
    if b is None or b.status != "approved":
        raise Blocked(["batch is not approved"])
    enrolled, blocked = [], []
    for m in db.query(HoaBatchMember).filter(HoaBatchMember.batch_id == b.id, HoaBatchMember.review_status != "rejected"):
        try:
            e = _enroll(db, m, by=by, start=start)
            enrolled.append(e.contact_id)
        except Blocked as x:
            blocked.append({"contact_id": m.contact_id, "reasons": x.reasons})
    b.status, b.enrolled_at = "enrolled", now_iso()
    audit(db, by, "enroll_batch", b.id, enrolled=len(enrolled), blocked=len(blocked))
    db.commit()
    return {"enrolled": enrolled, "blocked": blocked}


def _idem(contact_id: str, campaign_key: str, version: str, step: int) -> str:
    return f"{contact_id}|{campaign_key}|{version}|{step}"


def _enroll(db, m: HoaBatchMember, *, by: str, start: datetime | None) -> HoaEnrollment:
    c = db.get(HoaContact, m.contact_id)
    if c is None:
        raise Blocked(["no such contact"])
    a = db.get(HoaAssociation, m.association_id) if m.association_id else None
    reasons = contact_blocks(db, c, association=a, campaign_key=m.campaign_key)
    if db.query(HoaEnrollment).filter(HoaEnrollment.contact_id == c.id).first():
        reasons.append("contacted before (no re-enrollment)")
    org = db.get(HoaMgmtOrg, c.org_id) if c.org_id else None
    if org is not None and org.lock_contact_id and org.lock_contact_id != c.id and not org.independent_managers_ok:
        reasons.append("another contact at this company is already in a conversation")
    if reasons:
        raise Blocked(reasons)
    ts = now_iso()
    e = HoaEnrollment(id=str(uuid.uuid4()), contact_id=c.id, org_id=c.org_id or "", association_id=m.association_id or "",
                      campaign_key=m.campaign_key, campaign_version=CAMPAIGN_VERSION, status="active",
                      custom_subject_1=m.custom_subject_1, custom_body_1=m.custom_body_1, approved_by=by,
                      batch_id=m.batch_id, enrolled_at=ts)
    db.add(e)
    for step, when in plan_schedule(start or datetime.now(timezone.utc)).items():
        db.add(HoaOutreachEvent(
            id=str(uuid.uuid4()), idempotency_key=_idem(c.id, m.campaign_key, CAMPAIGN_VERSION, step),
            enrollment_id=e.id, contact_id=c.id, org_id=c.org_id or "", campaign_key=m.campaign_key,
            campaign_version=CAMPAIGN_VERSION, step=step, status="scheduled", scheduled_for=when.isoformat(),
            created_at=ts, updated_at=ts))
    if org is not None and not org.lock_contact_id:
        org.lock_contact_id, org.lock_since = c.id, ts
    if a is not None and a.status in el.EARLY_STAGES | {"approved_batch"}:
        a.status = "outreach"
    db.flush()
    return e


def revoke_contact(db, contact_id: str, by: str) -> None:
    c = db.get(HoaContact, contact_id)
    if c is None:
        return
    c.send_approved, c.updated_at = 0, now_iso()
    for e in db.query(HoaEnrollment).filter(HoaEnrollment.contact_id == c.id, HoaEnrollment.status.in_(("active", "paused"))):
        _stop(db, e, f"approval revoked by {by}")
    audit(db, by, "revoke_contact", c.id)
    db.commit()


# ── Preview (writes nothing) ─────────────────────────────────────────────

def preview(db, contact_id: str, campaign_key: str, association_id: str = "", *,
            custom_subject_1: str = "", custom_body_1: str = "", start: datetime | None = None) -> dict:
    c = db.get(HoaContact, contact_id)
    if c is None or campaign_key not in CAMPAIGNS:
        raise Blocked(["no such contact or campaign"])
    a = db.get(HoaAssociation, association_id) if association_id else None
    if a is None and campaign_key == "A_community_manager" and c.best_association_id:
        a = db.get(HoaAssociation, c.best_association_id)
    org = db.get(HoaMgmtOrg, c.org_id) if c.org_id else None
    sched = plan_schedule(start or datetime.now(timezone.utc))
    custom = (custom_subject_1, custom_body_1) if custom_subject_1 and custom_body_1 else None
    steps = []
    for day, _s, _b in CAMPAIGNS[campaign_key]["steps"]:
        msg = compose(db, custom, c, a, org, campaign_key, day)
        steps.append({"day": day, "scheduled_for": sched[day].isoformat(), **msg})
    blocks = contact_blocks(db, c, association=a, campaign_key=campaign_key)
    gb = global_blocks(db)
    return {"to": c.email, "campaign": campaign_key, "version": CAMPAIGN_VERSION, "association_id": a.id if a else "",
            "steps": steps, "contact_blocks": blocks, "global_blocks": gb, "caps": daily_caps(db),
            "would_send": not blocks and not gb and not any(s["unresolved"] for s in steps)}


# ── Sending ──────────────────────────────────────────────────────────────

def _stop(db, e: HoaEnrollment, reason: str) -> None:
    if e.status in ("stopped", "completed"):
        return
    e.status, e.stop_reason, e.stopped_at = "stopped", reason, now_iso()
    for ev in db.query(HoaOutreachEvent).filter(HoaOutreachEvent.enrollment_id == e.id,
                                                HoaOutreachEvent.status == "scheduled"):
        ev.status, ev.reason, ev.updated_at = "cancelled", reason, now_iso()
    org = db.get(HoaMgmtOrg, e.org_id) if e.org_id else None
    if org is not None and org.lock_contact_id == e.contact_id:
        # The lock stays while a person handles a reply; released only when a
        # conversation ends without one (opt-out, bounce, complaint, revoke).
        if reason.startswith(("opt_out", "bounce", "complaint", "approval revoked", "do_not_contact")):
            org.lock_contact_id, org.lock_since = "", ""


def _claim(db, ev_id: str, now: datetime) -> bool:
    """Atomic: only one worker (or retry) can move a step to 'sending'."""
    n = (db.query(HoaOutreachEvent)
         .filter(HoaOutreachEvent.id == ev_id, HoaOutreachEvent.status == "scheduled")
         .update({"status": "sending", "updated_at": now_iso(), "attempted_at": now.isoformat(),
                  "attempted_day": now.astimezone(HOUSTON).date().isoformat()}, synchronize_session=False))
    db.commit()
    return n == 1


ATTEMPTED = ("sending", "sent", "failed")


def day_counts(db, day: str) -> dict:
    rows = db.query(HoaOutreachEvent).filter(HoaOutreachEvent.attempted_day == day,
                                             HoaOutreachEvent.status.in_(ATTEMPTED)).all()
    return {"first": sum(1 for r in rows if r.step == 1), "total": len(rows),
            "contacts": {r.contact_id for r in rows},
            "last_at": max((r.attempted_at for r in rows if r.attempted_at), default="")}


def run_due(db, now: datetime | None = None, transport=None, limit: int = 50) -> dict:
    """Send what is due, if — and only if — every gate is open. With any
    switch off this returns at once and touches nothing."""
    now = now or datetime.now(timezone.utc)
    transport = transport or get_transport()
    sw = switches(db)
    if sw["pause_reason"]:
        return {"ran": False, "why": f"paused: {sw['pause_reason']}", "sent": 0}
    if not sw["campaign_on"] or not sw["sender_on"] or sw["dry_run"]:
        return {"ran": False, "why": "switches off or dry run", "sent": 0}
    if not transport.configured:
        return {"ran": False, "why": "no sender configured", "sent": 0}
    if sw["identity_missing"]:
        return {"ran": False, "why": "sender identity incomplete", "sent": 0}
    local = now.astimezone(HOUSTON)
    if not is_business_day(local.date()) or not (SEND_START <= local.time() <= SEND_END):
        return {"ran": False, "why": "outside Houston business hours", "sent": 0}
    caps, gap = sw["caps"], sw["min_gap_seconds"]
    today = local.date().isoformat()
    counts = day_counts(db, today)
    last_at = datetime.fromisoformat(counts["last_at"]) if counts["last_at"] else None
    due = (db.query(HoaOutreachEvent)
           .filter(HoaOutreachEvent.status == "scheduled", HoaOutreachEvent.scheduled_for <= now.isoformat())
           .order_by(HoaOutreachEvent.step.desc(), HoaOutreachEvent.scheduled_for).limit(limit).all())
    # Follow-ups first: they finish conversations already started.
    sent = blocked = failed = deferred = 0
    ident = identity(db)
    for ev in due:
        if counts["total"] >= caps["total"]:
            deferred += 1
            continue
        if ev.step == 1 and counts["first"] >= caps["first"]:
            deferred += 1
            continue
        if ev.contact_id in counts["contacts"]:
            deferred += 1          # never two emails to one person in a day
            continue
        if last_at is not None and gap and (now - last_at).total_seconds() < gap:
            deferred += 1          # no bursts: the next one waits for a later run
            continue
        if not _claim(db, ev.id, now):
            continue
        counts["total"] += 1
        counts["first"] += int(ev.step == 1)
        counts["contacts"].add(ev.contact_id)
        last_at = now
        ev = db.get(HoaOutreachEvent, ev.id)
        db.refresh(ev)
        e = db.get(HoaEnrollment, ev.enrollment_id)
        c = db.get(HoaContact, ev.contact_id)
        a = db.get(HoaAssociation, e.association_id) if e and e.association_id else None
        org = db.get(HoaMgmtOrg, c.org_id) if c and c.org_id else None
        reasons = []
        if e is None or e.status != "active":
            reasons.append("enrollment not active")
        if c is None:
            reasons.append("contact gone")
        else:
            reasons += contact_blocks(db, c, association=a, campaign_key=ev.campaign_key)
        if org is not None and org.lock_contact_id and org.lock_contact_id != ev.contact_id and not org.independent_managers_ok:
            reasons.append("company conversation lock held by another contact")
        custom = (e.custom_subject_1, e.custom_body_1) if e is not None else None
        msg = compose(db, custom, c, a, org, ev.campaign_key, ev.step) if c is not None else {"unresolved": ["contact"]}
        if msg["unresolved"]:
            reasons.append("unresolved merge fields: " + ", ".join(msg["unresolved"]))
        if reasons:
            # A blocked step never reached the provider: it doesn't use the cap.
            ev.status, ev.reason, ev.updated_at = "blocked", "; ".join(reasons), now_iso()
            counts["total"] -= 1
            counts["first"] -= int(ev.step == 1)
            audit(db, "system", "send_blocked", ev.id, reasons=reasons)
            db.commit()
            blocked += 1
            continue
        ev.subject, ev.body, ev.attempts = msg["subject"], msg["body"], (ev.attempts or 0) + 1
        try:
            mid = transport.send(to=c.email, subject=msg["subject"], body=msg["body"], headers={
                "From": f"{ident['from_name']} <{ident['from_email']}>",
                "List-Unsubscribe": f"<{ident['working_unsubscribe_link']}>",
                "X-Sterling-Campaign": f"hoa:{ev.campaign_key}:{ev.campaign_version}:{ev.step}",
            })
        except Exception as exc:  # a failed send is not retried by itself: a person looks
            ev.status, ev.reason, ev.updated_at = "failed", str(exc)[:300], now_iso()
            audit(db, "system", "send_failed", ev.id, error=str(exc)[:300])
            db.commit()
            failed += 1
            if getattr(exc, "kind", "") in ("auth", "rejected", "policy"):
                risk_pause(db, f"provider {exc.kind} error: {str(exc)[:120]}")
                break
            continue
        ev.status, ev.provider, ev.provider_message_id = "sent", transport.name, mid
        ev.sent_at = ev.updated_at = now.isoformat()
        c.last_outreach_at = ev.sent_at
        if e is not None:
            if ev.step == STEP_DAYS[-1]:
                e.status = "completed"
            else:
                _respace(db, e, ev.step, now)
        audit(db, "system", "sent", ev.id, step=ev.step, campaign=ev.campaign_key)
        db.commit()
        sent += 1
    return {"ran": True, "sent": sent, "blocked": blocked, "failed": failed, "deferred": deferred,
            "caps": caps, "today": {"first": counts["first"], "total": counts["total"]}}


# ── Risk pause ───────────────────────────────────────────────────────────

def risk_pause(db, reason: str, by: str = "system") -> int:
    """Stop everything and tell a person. Only Alan can turn it back on."""
    set_cfg(db, PAUSE_REASON, reason[:300], by=by, commit=False)
    set_cfg(db, CAMPAIGN_ON, "0", by=by, commit=False)
    n = 0
    for e in db.query(HoaEnrollment).filter(HoaEnrollment.status == "active"):
        e.status, e.stop_reason = "paused", f"risk pause: {reason[:200]}"
        n += 1
    key = f"risk_pause:{now_iso()[:16]}"
    db.add(HoaTask(id=str(uuid.uuid4()), dedupe_key=key, kind="risk_pause",
                   title=f"HOA sending paused automatically: {reason[:200]}. Alan reviews before anything restarts.",
                   due_at=now_iso(), status="open", created_at=now_iso()))
    audit(db, by, "risk_pause", "", reason=reason, paused=n)
    db.commit()
    return n


def pause_all(db, by: str) -> int:
    """Big red button: campaign switch off and every active enrollment paused."""
    set_cfg(db, CAMPAIGN_ON, "0", by=by, commit=False)
    n = 0
    for e in db.query(HoaEnrollment).filter(HoaEnrollment.status == "active"):
        e.status, e.stop_reason = "paused", f"paused by {by}"
        n += 1
    audit(db, by, "pause_all", "", paused=n)
    db.commit()
    return n


def _bounce_check(db, at: datetime) -> None:
    since = (at - timedelta(days=7)).isoformat()
    sent = db.query(HoaOutreachEvent).filter(HoaOutreachEvent.status == "sent", HoaOutreachEvent.sent_at >= since).count()
    hard = db.query(HoaInboundEvent).filter(HoaInboundEvent.kind == "bounce_hard", HoaInboundEvent.received_at >= since).count()
    phase = daily_caps(db)["phase"]
    if (phase in ("pilot", "week2") and hard >= 2) or (hard >= 3 and sent and hard / sent >= 0.05):
        risk_pause(db, f"{hard} hard bounces in 7 days ({sent} sent)")


# ── Inbound: replies, opt-outs, bounces, complaints ──────────────────────

SUPPRESS_KINDS = {"opt_out", "bounce_hard", "complaint", "do_not_contact"}
STOP_KINDS = SUPPRESS_KINDS | {"reply", "out_of_office", "referral", "bounce_soft"}
TRIAGE_KINDS = {"reply", "out_of_office", "referral", "complaint", "opt_out"}


def next_business_morning(at: datetime) -> datetime:
    return next_send_slot(at + timedelta(days=1)).astimezone(HOUSTON).replace(hour=9, minute=0).astimezone(timezone.utc)


def record_inbound(db, email: str, kind: str, *, detail: str = "", provider_message_id: str = "",
                   sentiment: str = "", at: datetime | None = None, by: str = "system") -> dict:
    """Any answer stops that contact's automation at once (out-of-office
    too, until a person looks). Opt-out, hard bounce, complaint and
    do-not-contact suppress the address for every HOA campaign right away
    (the law allows 10 business days; we do it now). A person gets a triage
    task; interested replies are due within one business day."""
    if kind not in STOP_KINDS:
        raise ValueError(kind)
    at = at or datetime.now(timezone.utc)
    e_norm = (email or "").strip().lower()
    c = db.query(HoaContact).filter(HoaContact.email_norm == e_norm).first() if e_norm else None
    db.add(HoaInboundEvent(id=str(uuid.uuid4()), email_norm=e_norm, contact_id=c.id if c else "", kind=kind,
                           sentiment=sentiment if kind == "reply" else "", detail=detail[:2000],
                           provider_message_id=provider_message_id, received_at=at.isoformat()))
    if kind in SUPPRESS_KINDS and e_norm and db.get(HoaSuppression, e_norm) is None:
        db.add(HoaSuppression(email_norm=e_norm, reason=kind, source="inbound", created_at=at.isoformat()))
    stopped = 0
    if c is not None:
        if kind in SUPPRESS_KINDS:
            c.suppressed, c.suppressed_reason, c.send_approved = 1, kind, 0
        if kind in ("reply", "referral"):
            c.reply_count = (c.reply_count or 0) + 1
        for e in db.query(HoaEnrollment).filter(HoaEnrollment.contact_id == c.id, HoaEnrollment.status.in_(("active", "paused"))):
            _stop(db, e, kind)
            stopped += 1
            if kind in ("reply", "referral") and e.association_id:
                a = db.get(HoaAssociation, e.association_id)
                if a is not None and a.status in ("outreach", "approved_batch", "eligible"):
                    a.status = "responded"
        if provider_message_id:
            ev = db.query(HoaOutreachEvent).filter(HoaOutreachEvent.provider_message_id == provider_message_id).first()
            if ev is not None:
                if kind == "reply":
                    ev.reply_at = at.isoformat()
                elif kind == "opt_out":
                    ev.opt_out_at = at.isoformat()
                elif kind.startswith("bounce"):
                    ev.delivery_status = "bounced_hard" if kind == "bounce_hard" else "bounced_soft"
        el.rescreen(db, [c.id], by=by)
    if kind in TRIAGE_KINDS:
        key = f"triage:{c.id if c else e_norm}:{at.date().isoformat()}:{kind}"
        if db.query(HoaTask).filter(HoaTask.dedupe_key == key).first() is None:
            interested = kind == "reply" and sentiment == "positive"
            title = (f"Interested reply from {e_norm}: answer within one business day. Ask if the HOA controls wood "
                     f"fencing, the scope and timing, who decides, and whether an assessment helps."
                     if interested else f"{kind.replace('_', ' ').title()} from {e_norm}: a person reads it (never automatic).")
            db.add(HoaTask(id=str(uuid.uuid4()), dedupe_key=key, kind="reply_triage",
                           contact_id=c.id if c else "", org_id=(c.org_id if c else "") or "",
                           title=title, due_at=next_send_slot(at + timedelta(days=1)).isoformat(),
                           status="open", created_at=now_iso()))
    audit(db, by, "inbound", e_norm, kind=kind, sentiment=sentiment, stopped=stopped)
    db.commit()
    if kind == "complaint" and daily_caps(db)["phase"] in ("pilot", "week2"):
        risk_pause(db, "a complaint during the pilot")
    elif kind == "complaint":
        since = (at - timedelta(days=30)).isoformat()
        sent = db.query(HoaOutreachEvent).filter(HoaOutreachEvent.status == "sent", HoaOutreachEvent.sent_at >= since).count()
        comp = db.query(HoaInboundEvent).filter(HoaInboundEvent.kind == "complaint", HoaInboundEvent.received_at >= since).count()
        if not sent or comp / sent >= 0.001:
            risk_pause(db, f"complaint rate {comp}/{sent} in 30 days")
    if kind == "bounce_hard":
        _bounce_check(db, at)
    return {"contact_id": c.id if c else None, "stopped_enrollments": stopped, "suppressed": kind in SUPPRESS_KINDS}


def record_delivery(db, provider_message_id: str, status: str) -> bool:
    """Provider webhook contract: delivered | bounced_soft | bounced_hard."""
    ev = db.query(HoaOutreachEvent).filter(HoaOutreachEvent.provider_message_id == provider_message_id).first()
    if ev is None or status not in ("delivered", "bounced_soft", "bounced_hard"):
        return False
    ev.delivery_status, ev.updated_at = status, now_iso()
    db.commit()
    if status == "bounced_hard":
        c = db.get(HoaContact, ev.contact_id)
        record_inbound(db, c.email if c else "", "bounce_hard", provider_message_id=provider_message_id)
    return True


# ── After they answer: commercial qualification and the pipeline ─────────

QUALIFY_OUTCOMES = ("qualified", "no_fit", "no_interest", "needs_follow_up")


def qualify(db, association_id: str, *, by: str, outcome: str, controls_wood: str = "", scope: str = "",
            timing: str = "", decision_maker: str = "", assessment_useful: str = "", note: str = "") -> HoaAssociation:
    """Only after a response. Qualified opens an opportunity and a walkthrough
    task; no-fit and no-interest are held and never re-enrolled."""
    if outcome not in QUALIFY_OUTCOMES:
        raise Blocked(["unknown outcome"])
    a = db.get(HoaAssociation, association_id)
    if a is None:
        raise Blocked(["no such association"])
    if a.status not in ("responded", "commercial_qualification"):
        raise Blocked(["qualify only after they answer (status must be responded)"])
    answers = {"controls_wood": controls_wood, "scope": scope, "timing": timing, "decision_maker": decision_maker,
               "assessment_useful": assessment_useful, "note": note, "by": by, "at": now_iso()}
    ev = el._j(a.evidence_json, [])
    ev.append({"url": "", "note": "Qualification: " + json.dumps(answers), "source": by, "date": now_iso()[:10]})
    a.evidence_json = json.dumps(ev)
    if outcome == "qualified":
        a.commercial_fit, a.status = "confirmed", "commercial_qualification"
        if not db.query(HoaOpportunity).filter(HoaOpportunity.association_id == a.id,
                                                HoaOpportunity.stage.notin_(("won", "lost"))).first():
            open_opportunity(db, a.id, by=by, stage="commercial_qualification", commit=False,
                             next_action="Schedule the walkthrough", notes=note)
        key = f"walkthrough:{a.id}"
        if db.query(HoaTask).filter(HoaTask.dedupe_key == key).first() is None:
            db.add(HoaTask(id=str(uuid.uuid4()), dedupe_key=key, kind="walkthrough", association_id=a.id,
                           title="Schedule a walkthrough, then write the phased, itemized proposal.",
                           due_at=next_send_slot(datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
                           status="open", created_at=now_iso()))
    elif outcome == "no_fit":
        a.commercial_fit, a.status, a.hold_reason = "no_fit", "held", "no_fit_after_reply"
    elif outcome == "no_interest":
        a.status, a.hold_reason = "nurture", "no_interest"
    a.updated_at = now_iso()
    audit(db, by, "qualify", a.id, outcome=outcome, **{k: v for k, v in answers.items() if k not in ("by", "at")})
    db.commit()
    return a


def open_opportunity(db, association_id: str, *, by: str, decision_maker_contact_id: str = "",
                     commit: bool = True, **fields) -> HoaOpportunity:
    """A person opens an opportunity; any cold automation touching that
    association or that decision maker stops."""
    o = HoaOpportunity(id=str(uuid.uuid4()), association_id=association_id,
                       decision_maker_contact_id=decision_maker_contact_id, owner=by,
                       stage=fields.pop("stage", "commercial_qualification"), created_at=now_iso(), updated_at=now_iso(),
                       **fields)
    db.add(o)
    for e in db.query(HoaEnrollment).filter(HoaEnrollment.status.in_(("active", "paused"))).all():
        if e.association_id == association_id or (decision_maker_contact_id and e.contact_id == decision_maker_contact_id):
            _stop(db, e, "active opportunity")
    audit(db, by, "open_opportunity", association_id)
    if commit:
        db.commit()
    return o


def contacts_for_association(db, association_id: str) -> list[HoaContact]:
    ids = [l.contact_id for l in db.query(HoaContactLink).filter(HoaContactLink.association_id == association_id)]
    return db.query(HoaContact).filter(HoaContact.id.in_(ids)).all() if ids else []


# ── Metrics, planning, daily trail ───────────────────────────────────────

LATE = ("walkthrough_scheduled", "proposal_sent", "board_decision", "won")


def metrics(db) -> dict:
    """Organizations, communities and unique recipients are counted apart."""
    from collections import Counter
    contacts = db.query(HoaContact).all()
    held_reason, excl_reason = Counter(), Counter()
    for c in contacts:
        if c.eligibility in ("held", "excluded"):
            for r in el._j(c.eligibility_reasons_json, []):
                (excl_reason if c.eligibility == "excluded" else held_reason)[r] += 1
    events = db.query(HoaOutreachEvent).all()
    inbound = db.query(HoaInboundEvent).all()
    opps = db.query(HoaOpportunity).all()
    assoc_status = Counter(a for (a,) in db.query(HoaAssociation.status))
    won = [o for o in opps if o.stage == "won"]
    approved_members = (db.query(HoaBatchMember).join(HoaBatch, HoaBatch.id == HoaBatchMember.batch_id)
                        .filter(HoaBatch.status.in_(("approved", "enrolled")), HoaBatchMember.review_status != "rejected").count())
    return {
        "registry_rows": db.query(HoaSourceRecord).count(),
        "provisional_associations": db.query(HoaAssociation).count(),
        "management_orgs": db.query(HoaMgmtOrg).count(),
        "communities_with_a_contact": db.query(HoaContactLink.association_id).filter(HoaContactLink.association_id != "").distinct().count(),
        "professional_contacts": len(contacts),
        "unique_emails": sum(1 for c in contacts if c.email_norm),
        "unique_valid_emails": sum(1 for c in contacts if c.email_norm and c.syntax_valid and c.domain_check == "mx_ok"),
        "channel_eligible": sum(1 for c in contacts if c.eligibility == "eligible"),
        "held": sum(1 for c in contacts if c.eligibility == "held"),
        "excluded": sum(1 for c in contacts if c.eligibility == "excluded"),
        "held_by_reason": dict(held_reason),
        "excluded_by_reason": dict(excl_reason),
        "batch_approved": approved_members,
        "sent": sum(1 for e in events if e.status == "sent"),
        "first_touches_sent": sum(1 for e in events if e.status == "sent" and e.step == 1),
        "delivered": sum(1 for e in events if e.delivery_status == "delivered"),
        "bounced": sum(1 for i in inbound if i.kind in ("bounce_hard", "bounce_soft")),
        "opted_out": sum(1 for i in inbound if i.kind == "opt_out"),
        "complaints": sum(1 for i in inbound if i.kind == "complaint"),
        "replies": sum(1 for i in inbound if i.kind in ("reply", "referral")),
        "positive_replies": sum(1 for i in inbound if i.kind == "reply" and i.sentiment == "positive"),
        "commercial_qualifications": db.query(HoaAssociation).filter(HoaAssociation.commercial_fit == "confirmed").count(),
        "walkthroughs": sum(1 for o in opps if o.stage in LATE),
        "proposals": sum(1 for o in opps if o.stage in LATE[1:]),
        "wins": len(won),
        "revenue_cents": sum(o.quoted_value_cents or 0 for o in won),
        "communities_by_stage": dict(assoc_status),
    }


def planning(db, eligible_unique: int) -> dict:
    """Planning arithmetic only, not a forecast."""
    first_per_day = daily_caps(db)["first"]
    days = -(-eligible_unique // first_per_day) if eligible_unique and first_per_day else 0
    return {"average_contract": 30000, "wins_needed": 34, "goal": 30000 * 34, "assumed_close_rate": 0.25,
            "proposals_needed": 136, "eligible_unique_contacts": eligible_unique, "first_touches_per_day": first_per_day,
            "business_days_for_first_touches": days, "plus_follow_up_business_days": 17 if days else 0,
            "note": "Arithmetic, not a forecast. Measure the real numbers."}


def snapshot_today(db) -> dict:
    day = datetime.now(timezone.utc).astimezone(HOUSTON).date().isoformat()
    m = metrics(db)
    row = db.get(HoaDailySnapshot, day)
    if row is None:
        db.add(HoaDailySnapshot(day=day, metrics_json=json.dumps(m), updated_at=now_iso()))
    else:
        row.metrics_json, row.updated_at = json.dumps(m), now_iso()
    db.commit()
    return m
