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
ASSESSMENT_DEFAULT = "a fence condition assessment"
ASSESSMENT_APPROVED = "a complimentary fence condition assessment"
PROPOSED_SENDER = {"from_name": "Alan Bonner | Sterling Fence Staining", "from_email": "alan@hoa.sterlingfencetx.com",
                   "reply_to_email": "hoa@sterlingfencetx.com",
                   "status": "approved by Alan 2026-12-22 (also the identity defaults); sending domain verified at "
                             "Bulko. The reply mailbox and mail to the From address are not set up yet."}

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
ASSESSMENT_OK = "hoa_assessment_offer_approved"   # "complimentary" in the emails; Alan approved it in
# writing 2026-12-22 ("I approve offering a complimentary fence assessment"), so it defaults on.
BATCH_MAX = "hoa_batch_max"
DISCOVERY_SOURCES = "hoa_discovery_sources"
DEFAULTS = {CAMPAIGN_ON: "0", SENDER_ON: "0", DRY_RUN: "1", PILOT_CAP: "15", IDENTITY: "{}",
            RAMP_PHASE: "pilot", PROVIDER_DAILY_LIMIT: "0", MIN_GAP_SECONDS: "300", PAUSE_REASON: "",
            CASE_STUDY_OK: "0", ASSESSMENT_OK: "1", BATCH_MAX: "25", DISCOVERY_SOURCES: "[]"}

# Conservative proposed caps (brief V2 §7). Not permission, not a delivery
# promise; a smaller provider limit always wins. Never ramps by itself.
RAMP = {
    "pilot": {"label": "Week 1 / approved pilot", "first": 5, "total": 10},
    "week2": {"label": "Week 2", "first": 10, "total": 30},
    "weeks3_4": {"label": "Weeks 3-4", "first": 15, "total": 60},
    "month2": {"label": "Month 2+ (low end)", "first": 20, "total": 80},
    "month2_plus": {"label": "Month 2+ (high end)", "first": 25, "total": 100},
}

# Phase 2: the unsubscribe link is made per recipient (services/hoa_unsubscribe.py),
# so the identity holds who TESTED it instead of one shared link.
IDENTITY_FIELDS = ("from_name", "from_email", "reply_to_email", "valid_company_postal_address",
                   "unsubscribe_endpoint_tested_by", "domain_auth_confirmed_by", "provider_terms_checked_by",
                   "reply_and_bounce_routing_confirmed_by", "links_and_phone_confirmed_by",
                   "in_house_crews_statement_confirmed_by", "verified_business_phone", "verified_business_website")
# Sender, phone and website were approved by Alan in writing (2026-12-22).
# The postal address and every "tested/confirmed by" item must still be
# filled and confirmed by a person; until then nothing can send.
IDENTITY_DEFAULTS = {"verified_business_phone": BUSINESS_PHONE, "verified_business_website": WEBSITE_URL,
                     "from_name": "Alan Bonner | Sterling Fence Staining",
                     "from_email": "alan@hoa.sterlingfencetx.com",
                     "reply_to_email": "hoa@sterlingfencetx.com"}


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


# The footer's mailing address comes from the server setting below (never
# from this public code), so it can be swapped for a business mailbox
# without touching the emails. An address saved in the dashboard settings
# wins over it.
POSTAL_ADDRESS_ENV = "HOA_POSTAL_ADDRESS"


def identity(db) -> dict:
    import os
    try:
        d = json.loads(_cfg(db, IDENTITY) or "{}")
    except ValueError:
        d = {}
    defaults = dict(IDENTITY_DEFAULTS, valid_company_postal_address=os.environ.get(POSTAL_ADDRESS_ENV, "").strip())
    return {k: ((d.get(k) or "").strip() or defaults.get(k, "")) for k in IDENTITY_FIELDS}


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
    t = get_transport(db)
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
        "assessment_offer_approved": _cfg(db, ASSESSMENT_OK) == "1",
        "assessment_offer_text": assessment_offer_text(db),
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
    out += health_blocks(db)
    return out


def health_blocks(db, now: datetime | None = None) -> list[str]:
    """Phase 2 gates that are about the system's health, not one contact."""
    from services import hoa_replies, hoa_unsubscribe
    out = []
    if daily_caps(db)["provider_limit"] <= 0:
        out.append("provider daily limit unknown (set hoa_provider_daily_limit from the real account)")
    if not hoa_unsubscribe.configured():
        out.append("unsubscribe link not configured (HOA_UNSUBSCRIBE_SECRET / HOA_PUBLIC_BASE_URL)")
    n_unc = db.query(HoaOutreachEvent).filter(HoaOutreachEvent.status.in_(("uncertain", "sending"))).count()
    if n_unc:
        out.append(f"{n_unc} send(s) with an uncertain or unfinished outcome: a person reconciles them first")
    if (db.query(HoaOutreachEvent.id).filter(HoaOutreachEvent.status == "sent").first() is not None
            and not hoa_replies.inbound_fresh(db, now)):
        out.append("reply mailbox not read in the last 30 minutes: sending waits so no reply is missed")
    return out


# ── Transport (who actually sends) ───────────────────────────────────────

# Transports live in services/hoa_transport.py (Phase 2). DisabledTransport
# is the default; a real relay is used only when readiness() is complete.
from services.hoa_transport import (  # noqa: E402
    ACCEPTED, DEFERRED, REJECTED, UNCERTAIN, DisabledTransport, SendResult, TransportError,
)


class MockTransport:
    """Tests only: remembers what it would have sent."""
    name = "mock"
    configured = True

    def __init__(self, fail: str = ""):
        self.sent: list[dict] = []
        self.fail = fail

    def send(self, *, to: str, subject: str, body: str, headers: dict, message_id: str = ""):
        if self.fail == "uncertain":
            return SendResult(UNCERTAIN, response="mock: connection dropped after DATA")
        if self.fail:
            raise TransportError("mock failure", self.fail)
        self.sent.append({"to": to, "subject": subject, "body": body, "headers": headers, "message_id": message_id})
        return f"mock-{len(self.sent)}"


_TRANSPORT = None   # tests set a MockTransport here; production reads readiness


def get_transport(db=None):
    if _TRANSPORT is not None:
        return _TRANSPORT
    if db is None:
        return DisabledTransport()
    from services.hoa_transport import from_config
    return from_config(db)


# ── Campaigns ────────────────────────────────────────────────────────────

# v4 (2026-12-22): rewritten for launch. Campaign A is about one community's
# fence; Campaign B is about a long-term vendor relationship with a
# management company. One ask per email, written as Alan. No numbers, review
# counts, savings or guarantees: the only project detail is the case-study
# line, which stays generic until the client approves (CASE_STUDY_OK), and
# "complimentary" appears only once Alan approves the offer (ASSESSMENT_OK).
CAMPAIGN_VERSION = "2026-12-22.v4"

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
             "I'm Alan, owner of Sterling Fence Staining here in Houston. We clean, repair and stain wood fences "
             "for HOAs with our own crews, so the community works with one contractor from start to finish.\n\n"
             "A community fence that looks tired is often still solid and can be restored instead of replaced. "
             "Here's how we handle HOA projects:\n"
             f"{HOA_PAGE_URL}\n\n"
             "Does {{hoa_name}} have any wood perimeter or common-area fence that's due for cleaning, staining "
             "or repairs?"),
            (5, "A little more about Sterling",
             "Hi {{first_name_or_team}},\n\n"
             "Choosing a fence contractor means answering to the board and the residents, so I wanted to share "
             "what our customers say about us:\n"
             f"{GOOGLE_REVIEWS_URL}\n\n"
             "Our own crews do the cleaning, the wood repairs and the staining, and you have one person to call "
             "the whole way through.\n\n"
             "Is fence work something {{hoa_name}} is planning for an upcoming budget?"),
            (12, "Restore before you replace",
             "Hi {{first_name_or_team}},\n\n"
             "Before a board budgets for a new fence, it helps to know how much of the old one is still sound. "
             "We walk the fence and put together an itemized, board-ready proposal that shows:\n\n"
             "- Which sections only need cleaning and stain\n"
             "- Which pickets, posts and rails need repair, counted and priced\n"
             "- What to do first, and how to split the work into phases that fit the budget\n\n"
             "We're taking this approach right now on {{approved_hoa_case_study_text}}.\n\n"
             "Would {{assessment_offer}} at {{hoa_name}} be useful for your next board meeting?"),
            (24, "Fence maintenance at {{hoa_name}}, whenever it's time",
             "Hi {{first_name_or_team}},\n\n"
             "This is my last note for now. If fence work isn't on the agenda yet, I'd still be glad to help when "
             "it is, whether that's a budget number, a second opinion on a replacement quote or a repair list.\n\n"
             "You can see more of our work here:\n"
             f"{WEBSITE_URL}\n\n"
             "Are you the right person to talk to about fence maintenance at {{hoa_name}}?"),
        ],
    },
    "B_mgmt_company": {
        "label": "Campaign B: management company partnership",
        "steps": [
            (1, "Houston HOA fence maintenance vendor",
             "Hi {{first_name_or_team}},\n\n"
             "I'm Alan, owner of Sterling Fence Staining. We clean, repair and stain wood HOA fences across "
             "Greater Houston with our own crews, so your managers have one contractor to call for all three.\n\n"
             "We're looking to be a long-term vendor for management companies: someone your team can hand any "
             "community's fence to without having to chase. Here's how we handle HOA projects:\n"
             f"{HOA_PAGE_URL}\n\n"
             "Who on your team handles vendor approval for fence work?"),
            (5, "A little more about Sterling",
             "Hi {{first_name_or_team}},\n\n"
             "When you bring a vendor to your boards, their work reflects on you. Here's what our customers say "
             "about us:\n"
             f"{GOOGLE_REVIEWS_URL}\n\n"
             "Every community gets the same thing from us: one point of contact, our own crews doing the "
             "cleaning, repairs and staining, and an itemized proposal the board can follow.\n\n"
             "Is there a vendor approval process we should start now, so we're ready when one of your "
             "communities needs fence work?"),
            (12, "Board-ready fence proposals for your communities",
             "Hi {{first_name_or_team}},\n\n"
             "A weathered wood fence often gets budgeted for replacement when much of it can still be restored. "
             "We walk the fence, count and price the repairs, and give you an itemized proposal, split into "
             "phases when the budget needs it, that you can take straight to the board.\n\n"
             "We're taking this approach right now on {{approved_hoa_case_study_text}}.\n\n"
             "Is there a community in your portfolio where {{assessment_offer}} would help with an upcoming "
             "budget?"),
            (24, "A fence contractor for your communities",
             "Hi {{first_name_or_team}},\n\n"
             "Last note from me for now. We're after long-term relationships with management companies, not "
             "one-off jobs: one contractor your managers can call for cleaning, staining and wood repairs at "
             "any community you oversee.\n\n"
             "More of our work is here:\n"
             f"{WEBSITE_URL}\n\n"
             "Would a 15-minute call before your next budget cycle make sense?"),
        ],
    },
}
STEP_DAYS = (1, 5, 12, 24)
_FIELD_RE = re.compile(r"\{\{\s*([a-z_]+)\s*\}\}")
_LEGAL_SUFFIX_RE = re.compile(r",?\s*\b(inc|incorporated|corp|corporation|llc)\b\.?$", re.I)


def case_study_text(db) -> str:
    return CASE_STUDY_APPROVED if _cfg(db, CASE_STUDY_OK) == "1" else CASE_STUDY_DEFAULT


def assessment_offer_text(db) -> str:
    return ASSESSMENT_APPROVED if _cfg(db, ASSESSMENT_OK) == "1" else ASSESSMENT_DEFAULT


def hoa_display_name(a: HoaAssociation | None) -> str:
    if a is None:
        return ""
    if (a.display_name or "").strip():
        return a.display_name.strip()
    return _LEGAL_SUFFIX_RE.sub("", (a.legal_name or "").strip()).strip(" ,")


def merge_values(db, contact: HoaContact, association: HoaAssociation | None, org: HoaMgmtOrg | None,
                 *, create_link: bool = False) -> dict:
    from services.hoa_unsubscribe import link_for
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
        "assessment_offer": assessment_offer_text(db),
        "verified_business_phone": ident["verified_business_phone"],
        "verified_business_website": ident["verified_business_website"],
        "valid_company_postal_address": ident["valid_company_postal_address"],
        "working_unsubscribe_link": link_for(db, contact, create=create_link) if contact is not None else "",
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


def compose(db, custom: tuple[str, str] | None, contact, association, org, campaign_key: str, step: int,
            *, create_link: bool = False) -> dict:
    steps = {d: (s, b) for d, s, b in CAMPAIGNS[campaign_key]["steps"]}
    subj_t, body_t = steps[step]
    if step == 1 and custom and custom[0] and custom[1]:
        subj_t, body_t = custom
    values = merge_values(db, contact, association, org, create_link=create_link)
    subject, m1 = render(subj_t, values)
    body, m2 = render(body_t + "\n\n" + FOOTER, values)
    return {"subject": subject, "body": body, "unresolved": sorted(set(m1 + m2)),
            "unsubscribe_url": values.get("working_unsubscribe_link", "")}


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
        from services.hoa_pipeline import pilot_minimum
        need = pilot_minimum(db)
        if keep and len(keep) < need:
            reasons.append(f"a pilot needs at least {need} contacts ({len(keep)} here); "
                           "only Alan's typed, audited pilot-minimum change lowers that")
    for m in keep:
        c = db.get(HoaContact, m.contact_id)
        a = db.get(HoaAssociation, m.association_id) if m.association_id else None
        bl = contact_blocks(db, c, association=a, campaign_key=m.campaign_key, need_approval=False) if c else ["contact gone"]
        if bl:
            reasons.append(f"{c.email if c else m.contact_id}: " + "; ".join(bl))
    if reasons:
        raise Blocked(reasons)
    ts = now_iso()
    # One conditional UPDATE: of two approvals at the same moment, one wins.
    if db.query(HoaBatch).filter(HoaBatch.id == b.id, HoaBatch.status == "draft").update(
            {"status": "approved", "approved_by": by, "approved_at": ts}, synchronize_session=False) != 1:
        db.rollback()
        raise Blocked(["batch is not a draft (approved or cancelled at the same moment)"])
    db.refresh(b)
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
    from services import hoa_guard
    reasons += hoa_guard.live_blocks(db, c, association=a, campaign_key=m.campaign_key)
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


def _claim(db, ev_id: str, now: datetime, message_id: str = "") -> bool:
    """Atomic: only one worker (or retry) can move a step to 'sending'. The
    RFC Message-ID is saved in the same write, BEFORE any provider call."""
    n = (db.query(HoaOutreachEvent)
         .filter(HoaOutreachEvent.id == ev_id, HoaOutreachEvent.status == "scheduled")
         .update({"status": "sending", "updated_at": now_iso(), "attempted_at": now.isoformat(),
                  "attempted_day": now.astimezone(HOUSTON).date().isoformat(),
                  "mime_message_id": message_id}, synchronize_session=False))
    db.commit()
    return n == 1


ATTEMPTED = ("sending", "sent", "failed", "uncertain")


def make_message_id(ev_id: str, now: datetime, domain: str = "") -> str:
    dom = (domain or "sterlingfencetx.com").split("@")[-1]
    return f"<hoa.{ev_id}.{int(now.timestamp())}@{dom}>"


def reserve_slot(db, day: str, first: bool, caps: dict) -> bool:
    """One conditional UPDATE: a slot exists only if the reserved count is
    still under the cap. Two workers can never both pass."""
    from sqlalchemy.exc import IntegrityError
    from hoa_models import HoaDailyCap
    if db.get(HoaDailyCap, day) is None:
        try:
            db.add(HoaDailyCap(day=day, first_reserved=0, total_reserved=0, updated_at=now_iso()))
            db.commit()
        except IntegrityError:
            db.rollback()
    q = db.query(HoaDailyCap).filter(HoaDailyCap.day == day, HoaDailyCap.total_reserved < caps["total"])
    vals = {"total_reserved": HoaDailyCap.total_reserved + 1, "updated_at": now_iso()}
    if first:
        q = q.filter(HoaDailyCap.first_reserved < caps["first"])
        vals["first_reserved"] = HoaDailyCap.first_reserved + 1
    n = q.update(vals, synchronize_session=False)
    db.commit()
    return n == 1


def release_slot(db, day: str, first: bool) -> None:
    from hoa_models import HoaDailyCap
    vals = {"total_reserved": HoaDailyCap.total_reserved - 1, "updated_at": now_iso()}
    if first:
        vals["first_reserved"] = HoaDailyCap.first_reserved - 1
    db.query(HoaDailyCap).filter(HoaDailyCap.day == day, HoaDailyCap.total_reserved > 0).update(
        vals, synchronize_session=False)
    db.commit()


def day_counts(db, day: str) -> dict:
    rows = db.query(HoaOutreachEvent).filter(HoaOutreachEvent.attempted_day == day,
                                             HoaOutreachEvent.status.in_(ATTEMPTED)).all()
    return {"first": sum(1 for r in rows if r.step == 1), "total": len(rows),
            "contacts": {r.contact_id for r in rows},
            "last_at": max((r.attempted_at for r in rows if r.attempted_at), default="")}


def _hold_uncertain(db, ev: HoaOutreachEvent, e: HoaEnrollment | None, why: str) -> None:
    """Outcome unknown: never resent automatically. The enrollment pauses
    and a person reconciles it (provider events may settle it first)."""
    ev.status, ev.send_outcome, ev.reason, ev.updated_at = "uncertain", UNCERTAIN, why[:300], now_iso()
    if e is not None and e.status == "active":
        e.status, e.stop_reason = "paused", "uncertain send outcome: reconcile before anything else"
    key = f"uncertain:{ev.id}"
    if db.query(HoaTask).filter(HoaTask.dedupe_key == key).first() is None:
        db.add(HoaTask(id=str(uuid.uuid4()), dedupe_key=key, kind="reconcile_send", contact_id=ev.contact_id,
                       org_id=ev.org_id or "", title="A send's outcome is unknown. Check the provider log for this "
                       "Message-ID, then mark it sent or not sent. Never resend without checking.",
                       due_at=now_iso(), status="open", created_at=now_iso()))
    audit(db, "system", "send_uncertain", ev.id, why=why[:300])


def run_due(db, now: datetime | None = None, transport=None, limit: int = 50) -> dict:
    """Send what is due, if — and only if — every gate is open. With any
    switch off this returns at once and touches nothing."""
    from services import hoa_guard
    now = now or datetime.now(timezone.utc)
    transport = transport or get_transport(db)
    sw = switches(db)
    if sw["pause_reason"]:
        return {"ran": False, "why": f"paused: {sw['pause_reason']}", "sent": 0}
    if not sw["campaign_on"] or not sw["sender_on"] or sw["dry_run"]:
        return {"ran": False, "why": "switches off or dry run", "sent": 0}
    if not transport.configured:
        return {"ran": False, "why": "no sender configured", "sent": 0}
    if sw["identity_missing"]:
        return {"ran": False, "why": "sender identity incomplete", "sent": 0}
    hb = health_blocks(db, now)
    if hb:
        return {"ran": False, "why": "; ".join(hb), "sent": 0}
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
    sent = blocked = failed = deferred = uncertain = 0
    ident = identity(db)
    for ev in due:
        if ev.contact_id in counts["contacts"]:
            deferred += 1          # never two emails to one person in a day
            continue
        if last_at is not None and gap and (now - last_at).total_seconds() < gap:
            deferred += 1          # no bursts: the next one waits for a later run
            continue
        is_first = ev.step == 1
        if not reserve_slot(db, today, is_first, caps):
            deferred += 1          # cap reached (atomic, across workers)
            continue
        if not _claim(db, ev.id, now, make_message_id(ev.id, now, ident.get("from_email", ""))):
            release_slot(db, today, is_first)
            continue
        counts["contacts"].add(ev.contact_id)
        last_at = now
        ev = db.get(HoaOutreachEvent, ev.id)
        db.refresh(ev)
        e = db.get(HoaEnrollment, ev.enrollment_id)
        c = hoa_guard.lock_contact(db, ev.contact_id)      # serialises with an opt-out on this contact
        a = db.get(HoaAssociation, e.association_id) if e and e.association_id else None
        org = db.get(HoaMgmtOrg, c.org_id) if c and c.org_id else None
        reasons = []
        if e is None or e.status != "active":
            reasons.append("enrollment not active")
        if c is None:
            reasons.append("contact gone")
        else:
            reasons += contact_blocks(db, c, association=a, campaign_key=ev.campaign_key)
            reasons += hoa_guard.live_blocks(db, c, association=a, campaign_key=ev.campaign_key)
        custom = (e.custom_subject_1, e.custom_body_1) if e is not None else None
        msg = (compose(db, custom, c, a, org, ev.campaign_key, ev.step, create_link=True)
               if c is not None else {"unresolved": ["contact"]})
        if msg["unresolved"]:
            reasons.append("unresolved merge fields: " + ", ".join(msg["unresolved"]))
        if reasons:
            # A blocked step never reached the provider: it doesn't use the cap.
            ev.status, ev.reason, ev.updated_at = "blocked", "; ".join(dict.fromkeys(reasons)), now_iso()
            if e is not None and e.status == "active" and any(
                    r.startswith(("existing client", "possible existing client", "open HOA opportunity",
                                  "residential overlap", "suppressed", "contact suppressed")) for r in reasons):
                _stop(db, e, "conflict found at send: " + reasons[0])
            audit(db, "system", "send_blocked", ev.id, reasons=reasons)
            db.commit()
            release_slot(db, today, is_first)
            blocked += 1
            continue
        ev.subject, ev.body, ev.attempts = msg["subject"], msg["body"], (ev.attempts or 0) + 1
        headers = {"_from_name": ident["from_name"], "_from_email": ident["from_email"],
                   "Reply-To": ident.get("reply_to_email") or ident["from_email"],
                   "_unsubscribe_url": msg.get("unsubscribe_url", ""),
                   "From": f"{ident['from_name']} <{ident['from_email']}>",
                   "List-Unsubscribe": f"<{msg.get('unsubscribe_url', '')}>",
                   "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
                   "X-Sterling-Campaign": f"hoa:{ev.campaign_key}:{ev.campaign_version}:{ev.step}"}
        try:
            res = transport.send(to=c.email, subject=msg["subject"], body=msg["body"], headers=headers,
                                 message_id=ev.mime_message_id)
        except TransportError as exc:  # definitely not handed over: not retried by itself, a person looks
            ev.status, ev.send_outcome, ev.reason, ev.updated_at = "failed", "not_accepted", str(exc)[:300], now_iso()
            audit(db, "system", "send_failed", ev.id, error=str(exc)[:300])
            db.commit()
            failed += 1
            if getattr(exc, "kind", "") in ("auth", "rejected", "policy"):
                risk_pause(db, f"provider {exc.kind} error: {str(exc)[:120]}")
                break
            continue
        except Exception as exc:  # noqa: BLE001 - unknown = maybe handed over: uncertain, never resent
            _hold_uncertain(db, ev, e, f"{type(exc).__name__} during send")
            db.commit()
            uncertain += 1
            break
        if isinstance(res, str):
            res = SendResult(ACCEPTED, provider_message_id=res)
        ev.provider_response = (res.response or "")[:300]
        if res.outcome == UNCERTAIN:
            _hold_uncertain(db, ev, e, res.response or "uncertain")
            db.commit()
            uncertain += 1
            break                     # stop the run: a person looks before anything else goes
        if res.outcome == DEFERRED and (res.extra or {}).get("rate_limited"):
            # Provider's hourly limit: NOT accepted, so it is safe to try at a
            # later run. Back to scheduled, slot returned, stop this run.
            ev.status, ev.send_outcome, ev.reason, ev.updated_at = "scheduled", "", "", now_iso()
            ev.attempts = max(0, (ev.attempts or 1) - 1)
            audit(db, "system", "send_rate_limited", ev.id, response=(res.response or "")[:120])
            db.commit()
            release_slot(db, today, is_first)
            deferred += 1
            break
        if res.outcome == REJECTED and res.kind == "suppressed":
            # The provider already blocks this address (an earlier bounce,
            # complaint or unsubscribe there). Ours follows; not a new bounce.
            ev.status, ev.send_outcome, ev.reason, ev.updated_at = "failed", REJECTED, (res.response or "")[:300], now_iso()
            if db.get(HoaSuppression, c.email_norm) is None:
                db.add(HoaSuppression(email_norm=c.email_norm, reason="provider_suppressed", source="provider_rcpt",
                                      created_at=now_iso()))
            c.suppressed, c.suppressed_reason, c.send_approved = 1, "provider_suppressed", 0
            if e is not None and e.status == "active":
                _stop(db, e, "do_not_contact (provider suppression list)")
            audit(db, "system", "send_refused_suppressed", ev.id)
            db.commit()
            failed += 1
            continue
        if res.outcome in (REJECTED, DEFERRED):
            ev.status, ev.send_outcome, ev.reason, ev.updated_at = "failed", res.outcome, (res.response or "")[:300], now_iso()
            audit(db, "system", "send_failed", ev.id, outcome=res.outcome, kind=res.kind)
            db.commit()
            failed += 1
            if res.outcome == REJECTED and res.kind in ("auth", "policy"):
                risk_pause(db, f"provider refused ({res.kind}): {(res.response or '')[:120]}")
                break
            continue
        ev.status, ev.send_outcome, ev.provider = "sent", ACCEPTED, getattr(transport, "provider", "") or transport.name
        ev.provider_message_id = res.provider_message_id or ""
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
    today_counts = day_counts(db, today)
    return {"ran": True, "sent": sent, "blocked": blocked, "failed": failed, "deferred": deferred,
            "uncertain": uncertain, "caps": caps, "today": {"first": today_counts["first"], "total": today_counts["total"]}}


def reconcile_stuck(db, now: datetime | None = None, *, older_than_minutes: int = 15, lookup=None) -> dict:
    """A step left in 'sending' (a crash mid-send) is never resent. If the
    provider can tell us (lookup(message_id) -> accepted|rejected|unknown) we
    settle it; otherwise it becomes 'uncertain' and waits for a person."""
    now = now or datetime.now(timezone.utc)
    cutoff = (now - timedelta(minutes=older_than_minutes)).isoformat()
    out = {"settled_sent": 0, "settled_not_sent": 0, "uncertain": 0}
    for ev in db.query(HoaOutreachEvent).filter(HoaOutreachEvent.status == "sending",
                                                HoaOutreachEvent.attempted_at <= cutoff).all():
        verdict = "unknown"
        if lookup is not None:
            try:
                verdict = lookup(ev.mime_message_id) or "unknown"
            except Exception:  # noqa: BLE001
                verdict = "unknown"
        if verdict == "accepted":
            ev.status, ev.send_outcome, ev.reconciled_at, ev.sent_at = "sent", ACCEPTED, now_iso(), ev.attempted_at
            out["settled_sent"] += 1
        elif verdict == "rejected":
            ev.status, ev.send_outcome, ev.reconciled_at = "failed", REJECTED, now_iso()
            out["settled_not_sent"] += 1
        else:
            _hold_uncertain(db, ev, db.get(HoaEnrollment, ev.enrollment_id), "left in 'sending' (worker stopped mid-send)")
            out["uncertain"] += 1
    if any(out.values()):
        audit(db, "system", "reconcile_stuck", "", **out)
    db.commit()
    return out


def settle_uncertain(db, event_id: str, *, by: str, outcome: str, note: str) -> HoaOutreachEvent:
    """A person's decision after checking the provider log. 'sent' or
    'not_sent'; neither resends anything. The paused enrollment stays paused
    until Alan resumes it."""
    ev = db.get(HoaOutreachEvent, event_id)
    if ev is None or ev.status not in ("uncertain", "sending"):
        raise Blocked(["not an uncertain send"])
    if outcome not in ("sent", "not_sent") or not (note or "").strip():
        raise Blocked(["say sent or not_sent, with a note"])
    if outcome == "sent":
        ev.status, ev.send_outcome, ev.sent_at = "sent", ACCEPTED, ev.attempted_at
    else:
        ev.status, ev.send_outcome = "failed", "not_sent_confirmed"
    ev.reconciled_at, ev.reason = now_iso(), f"settled by {by}: {note}"[:300]
    audit(db, by, "settle_uncertain", ev.id, outcome=outcome, note=note)
    db.commit()
    return ev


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
    if c is not None:
        from services.hoa_guard import lock_contact
        c = lock_contact(db, c.id) or c      # serialises with a send in progress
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
            ev = (db.query(HoaOutreachEvent).filter(HoaOutreachEvent.provider_message_id == provider_message_id).first()
                  or db.query(HoaOutreachEvent).filter(HoaOutreachEvent.mime_message_id == provider_message_id).first())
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
    if status == "delivered" and (ev.delivery_status or "").startswith("bounced"):
        return True          # out of order: a bounce is never undone by a later "delivered"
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


# ── Pilot preview (Phase 2C): writes nothing ─────────────────────────────

def pilot_preview(db, size: int = 15) -> dict:
    """Who WOULD go in a pilot batch right now, with the same one-per-company,
    one-per-person and never-contacted rules as build_batch, using a fresh
    screening and the live send-time checks. Nothing is written or approved.
    Fewer than 10 = say so; never loosen a rule to reach a number."""
    from collections import Counter
    from services import hoa_guard
    ctx = el._context(db)
    contacts_busy, orgs_busy, people_busy = _active_conversation_keys(db)
    ever = {e.contact_id for e in db.query(HoaEnrollment)}
    rows, held = [], Counter()
    for c in db.query(HoaContact).all():
        r = el.classify(db, c, ctx=ctx)
        if r["eligibility"] != "eligible":
            for x in r["reasons"] or ["community_hold"]:
                held[x] += 1
            continue
        a = db.get(HoaAssociation, r["best_association_id"]) if r["best_association_id"] else None
        live = hoa_guard.live_blocks(db, c, association=a, campaign_key=r["suggested_campaign"], hold=False)
        if live:
            held["live_check: " + live[0]] += 1
            continue
        rows.append((c, r, a))

    def rank(t):
        c, r, a = t
        return (el.TIER_RANK.get(a.tier if a else "", 3), el.PRIORITY_RANK.get(a.priority if a else "", 5),
                0 if r["channel_purpose"] == "named_professional" else 1, c.name or c.email)

    picked, skipped = [], Counter()
    for c, r, a in sorted(rows, key=rank):
        if len(picked) >= min(size, 15):
            break
        if c.id in contacts_busy or c.id in ever:
            skipped["already contacted or queued"] += 1
            continue
        if c.org_id and c.org_id in orgs_busy:
            skipped["same company already picked (one conversation per company)"] += 1
            continue
        if c.org_id and c.name and (c.org_id, c.name.strip().lower()) in people_busy:
            skipped["same person already picked"] += 1
            continue
        campaign = r["suggested_campaign"] or "A_community_manager"
        if campaign == "A_community_manager" and a is None:
            skipped["campaign A without a usable community"] += 1
            continue
        picked.append({"contact_id": c.id, "org_id": c.org_id, "campaign": campaign,
                       "association_id": a.id if (a and campaign == "A_community_manager") else "",
                       "channel_purpose": r["channel_purpose"], "source_use": r["source_use"]})
        contacts_busy.add(c.id)
        o = ctx["orgs"].get(c.org_id) if c.org_id else None
        if c.org_id and not (o is not None and o.independent_managers_ok):
            orgs_busy.add(c.org_id)
        if c.org_id and c.name:
            people_busy.add((c.org_id, c.name.strip().lower()))
    n = len(picked)
    from services.hoa_pipeline import pilot_minimum
    need = pilot_minimum(db)
    return {"would_pick": n, "pilot_minimum": need, "campaign_A": sum(1 for p in picked if p["campaign"] == "A_community_manager"),
            "campaign_B": sum(1 for p in picked if p["campaign"] == "B_mgmt_company"), "picked": picked,
            "eligible_before_dedupe": len(rows), "held_by_reason": dict(held), "skipped": dict(skipped),
            "enough_for_pilot": n >= need,
            "note": (f"Fewer than {need} appropriate contacts: do not launch; widen approved discovery instead."
                     if n < need else f"Enough for a {need}-15 pilot; Alan still reviews each one.")}
