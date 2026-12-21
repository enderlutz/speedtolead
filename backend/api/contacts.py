"""
Contacts — a mirror of the GHL contact list.

The lead boards show whoever had an opportunity card in one of two polled
pipelines. This shows *everyone*, in GHL's own order (newest added first), so
"who have we not sent an estimate to?" can be answered against the whole
customer base instead of a subset of it.

See services/contact_mirror.py for how the mirror is filled and deduped.
"""
from __future__ import annotations
import json
import logging
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func, or_

from database import get_db, Contact, Lead, Message, AutomationLog, CallRecording, SmsQueue
from api.auth import get_current_user, require_admin

router = APIRouter()
logger = logging.getLogger(__name__)

# The estimate text carries a proposal link; an outbound message containing
# one is proof it went out. Matched on the path, not the domain: the link
# moves from proposal.atpressurewash.com to a Sterling domain (Alan,
# 2026-10-08 — the mismatch got texts flagged as spam) and both must count.
PROPOSAL_LINK = "/proposal/"

# Events the send path writes. `estimate_sent_to_customer` is logged at the
# moment the customer SMS is dispatched (api/estimates.py:873) and is the
# authoritative record — cross-checked against the texted link and against
# `proposal_viewed` on 2026-09-29, the three disagreed on 2 of 1,330 leads.
SENT_EVENTS = (
    "estimate_sent_to_customer",
    "custom_proposal_sent",
    "scheduled_sms_sent",
)

# How long past its send_at a queued estimate may sit before we stop calling
# it sent. The worker is punctual — across all 22 scheduled sends in
# production the median was 0 minutes late and the worst ever was 1 — but it
# polls on a 30s cycle, sleeps 2s between sends and takes up to 20 a batch,
# so a legitimately busy run can land a couple of minutes behind. Five
# minutes clears that comfortably without letting a genuinely stalled worker
# masquerade as a success for long.
QUEUE_GRACE_MINUTES = 5


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _iso_z(dt: datetime) -> str:
    """Render a UTC datetime the way `sms_queue.send_at` is stored.

    send_at comes straight from the browser's `Date.toISOString()`, so it is
    always `...sss` + `Z`. These columns are Text and compared as text, so a
    cutoff built with `.isoformat()` (`+00:00`, six decimals) would only sort
    correctly by accident. Matching the stored shape keeps it exact.
    """
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _scheduled_send_state(db, lead_ids: list[str] | None) -> tuple[set[str], set[str]]:
    """Split leads with a queued estimate into (in-flight, overdue).

    A scheduled estimate counts as sent the moment it is queued — the whole
    point of the ten-minute button is not having to come back in ten minutes
    to find out whether a customer has a price.

    Reading the live queue rather than the schedule-time log event is what
    makes the double-check automatic and continuous instead of a one-off
    sweep: the instant the worker marks a row cancelled, failed or blocked it
    stops qualifying here, and the contact reverts to "never sent" on the
    next load. There is no reconciliation job to write, schedule or trust.

    The one row that must *not* count is one still pending well past its
    send_at. That means the worker is stalled and nothing is going out, so
    calling it sent would be precisely the silent failure that reads as a
    success until the customer never replies — the trap that cost three
    customers in September (services/sms_worker.py:138).
    """
    q = db.query(SmsQueue.lead_id, SmsQueue.send_at).filter(SmsQueue.status == "pending")
    if lead_ids is not None:
        if not lead_ids:
            return set(), set()
        q = q.filter(SmsQueue.lead_id.in_(lead_ids))

    latest: dict[str, str] = {}
    for lid, send_at in q.all():
        if not lid:
            continue
        # Newest wins if a lead somehow has two queued, so a fresh re-send
        # isn't judged overdue because of a stale row behind it.
        if lid not in latest or (send_at or "") > latest[lid]:
            latest[lid] = send_at or ""

    cutoff = _iso_z(datetime.now(timezone.utc) - timedelta(minutes=QUEUE_GRACE_MINUTES))
    in_flight = {lid for lid, sa in latest.items() if sa >= cutoff}
    overdue = {lid for lid, sa in latest.items() if sa < cutoff}
    return in_flight, overdue


def _dt(value) -> datetime | None:
    if not value:
        return None
    try:
        d = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _carrier_error(note: str | None) -> bool:
    """GHL writes the Twilio error into the SMS DND note when a number
    bounces ("TWILIO_ERROR_CODE: 30005"). That is a dead number, not an
    opt-out."""
    return bool(note) and ("TWILIO" in note.upper() or "ERROR" in note.upper())


def _stops(db, lead_ids: list[str] | None) -> tuple[set[str], set[str]]:
    """(leads who told us to stop — tagged by the objection scanner, never
    removed; leads flagged do-not-contact)."""
    from database import LeadObjection
    stops_q = db.query(LeadObjection.lead_id).filter(
        LeadObjection.category == "opt_out", LeadObjection.removed_at.is_(None))
    dnc_q = db.query(Lead.id).filter(Lead.do_not_contact.is_(True))
    if lead_ids is not None:
        if not lead_ids:
            return set(), set()
        stops_q = stops_q.filter(LeadObjection.lead_id.in_(lead_ids))
        dnc_q = dnc_q.filter(Lead.id.in_(lead_ids))
    return {r[0] for r in stops_q.distinct().all()}, {r[0] for r in dnc_q.all()}


def _last_send_times(db, lead_ids: list[str] | None) -> dict[str, datetime]:
    """lead_id -> when its latest estimate went out, from the log event or,
    belt and braces, the outbound text carrying the proposal link.
    `lead_ids=None` means every lead."""
    log = db.query(AutomationLog.lead_id, func.max(AutomationLog.created_at)) \
        .filter(AutomationLog.event_type.in_(SENT_EVENTS), AutomationLog.lead_id.isnot(None))
    # Belt and braces: an estimate texted before the log event existed
    # still counts. The link in an outbound message is the artefact.
    msgs = db.query(Message.lead_id, func.max(Message.created_at)) \
        .filter(Message.direction == "outbound", Message.body.contains(PROPOSAL_LINK),
                Message.lead_id.isnot(None))
    if lead_ids is not None:
        if not lead_ids:
            return {}
        log = log.filter(AutomationLog.lead_id.in_(lead_ids))
        msgs = msgs.filter(Message.lead_id.in_(lead_ids))
    last_send: dict[str, datetime] = {}
    for lid, t in list(log.group_by(AutomationLog.lead_id).all()) + list(msgs.group_by(Message.lead_id).all()):
        d = _dt(t)
        if d and (lid not in last_send or d > last_send[lid]):
            last_send[lid] = d
    return last_send


def _sent_since_intake(db, lead_ids: list[str] | None) -> set[str]:
    """Leads whose latest estimate send came AFTER the customer last filled
    the form. A customer who came back is a new lead again (Alan,
    2026-10-09): an estimate from months ago doesn't count as sent for this
    visit. `lead_ids=None` means every lead (for the stats)."""
    from services.intake import last_intakes

    last_send = _last_send_times(db, lead_ids)
    if lead_ids is not None and not lead_ids:
        return set()
    intakes = {lid: _dt(t) for lid, t in last_intakes(db, lead_ids).items()}
    return {lid for lid, sent in last_send.items()
            if not intakes.get(lid) or sent >= intakes[lid]}


# The fence companies texted in the June 2026 outreach blast (looking for
# companies to work with). Imported in one go: 235 contacts added between
# 10:00 and 11:00 UTC on 2026-06-12, no source, no tags. Not customers, never
# from an ad; they don't belong on the "needs an estimate" list (Alan,
# 2026-10-11). Every real customer added that day carries an ad source.
OUTREACH_FROM = "2026-06-12T10:00"
OUTREACH_TO = "2026-06-12T11:00"


def outreach_filter():
    from sqlalchemy import and_
    return and_(
        Contact.date_added >= OUTREACH_FROM, Contact.date_added < OUTREACH_TO,
        func.coalesce(Contact.source, "") == "",
        func.coalesce(Contact.tags_json, "[]") == "[]",
    )


# "Still need an estimate" counts real, open leads only (Alan, 2026-12-21: "it
# wouldn't make sense to count, oh, 10 leads came in today and only 5 were
# estimated when 5 of them ... were just random spam calls"). The 3 PM text
# said 545 "all time"; 238 of those never asked us for anything (callers,
# vendors, old customers texting about a job) and about 70 were already won,
# lost or archived. A contact counts only when its lead is a real lead
# (not the quiet mirror row) that isn't won, closed or archived.
CLOSED_STATUSES = ("archived", "closed")
CLOSED_STAGES = ("won", "closed")


def open_leads_filter(db):
    from database import Lead
    open_ids = db.query(Lead.id).filter(
        func.coalesce(Lead.pipeline_version, "") != "contact",
        func.coalesce(Lead.status, "").notin_(CLOSED_STATUSES),
        func.coalesce(Lead.sales_stage, "").notin_(CLOSED_STAGES),
    )
    return Contact.lead_id.in_(open_ids)


def _account_filter(query, account: str):
    """Sterling's contacts, or A&T's (Alan, 2026-10-23: an "A&T's Contacts"
    tab). A contact is A&T's when it came from one of A&T's GHL accounts."""
    from services.contact_mirror import at_location_ids
    at = at_location_ids()
    if account == "at":
        return query.filter(Contact.ghl_location_id.in_(at))
    return query.filter(or_(Contact.ghl_location_id.is_(None), ~Contact.ghl_location_id.in_(at)))


PW_WORDS = ("pressure", "power wash", "house wash", "soft wash", "driveway", "roof", "window", "gutter", "concrete", "patio")


def _service_guess(source: str, tags: list[str]) -> str:
    """Fence staining or pressure washing, from A&T's form and tags."""
    text = " ".join([source or "", *tags]).lower()
    if "fence" in text or "stain" in text:
        return "Fence staining"
    if any(w in text for w in PW_WORDS):
        return "Pressure washing"
    return ""


@router.get("/contacts")
def list_contacts(
    q: str | None = Query(None, description="name, phone or email substring"),
    estimate: str | None = Query(None, description="sent | not_sent"),
    has_lead: bool | None = Query(None),
    customers_only: bool = Query(False, description="real, open leads only: no outreach batch, no contacts that never became a lead, nobody won, closed or archived"),
    sort: str = Query("intake", description="intake — newest form fill first | added — GHL's own order"),
    account: str = Query("sterling", description="sterling | at (A&T's Pressure Washing)"),
    service: str | None = Query(None, description="A&T's only: fence | pressure"),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    user: dict = Depends(get_current_user),
):
    """One page of the mirror.

    Newest form fill first by default (Alan, 2026-10-09): a customer who
    came in months ago and filled the form again yesterday is a new lead
    again, and has to sit at the top of the list, not where their first
    visit left them. `sort=added` is GHL's own contact order.

    Each row carries the counts the team actually triages on: whether an
    estimate went out since they last came in, and how much history we hold
    (texts, calls). Counts are computed per page, so widening the page costs
    proportionally and nothing scans the whole table.
    """
    del user
    from services.intake import intake_counts, last_intakes

    db = get_db()
    try:
        query = _account_filter(db.query(Contact), account)

        if q:
            like = f"%{q.strip()}%"
            digits = "".join(ch for ch in q if ch.isdigit())
            clauses = [
                Contact.name.ilike(like),
                Contact.email.ilike(like),
                Contact.address.ilike(like),
            ]
            if digits:
                clauses.append(Contact.phone_key.like(f"%{digits[-10:]}%"))
            query = query.filter(or_(*clauses))

        if customers_only:
            query = query.filter(~outreach_filter(), open_leads_filter(db))

        if has_lead is True:
            query = query.filter(Contact.lead_id.isnot(None))
        elif has_lead is False:
            query = query.filter(Contact.lead_id.is_(None))

        total = query.count()
        if account == "at" and service in ("fence", "pressure"):
            want = "Fence staining" if service == "fence" else "Pressure washing"
            keep = [cid for cid, src, tags in query.with_entities(Contact.id, Contact.source, Contact.tags_json).all()
                    if _service_guess(src or "", _tags(tags)) == want]
            query = query.filter(Contact.id.in_(keep or [""]))
            total = len(keep)

        # When each contact last came in: their latest real form fill
        # (services/intake.py — which needs the texts around each card, so
        # it is worked out here rather than in SQL), falling back to the GHL
        # added date. The whole matching set is ordered in Python and then
        # paged; it is a two-thousand-row table. NULLS LAST: a contact with
        # no dateAdded must not outrank Amy May.
        heads = query.with_entities(Contact.id, Contact.lead_id, Contact.date_added).all()
        fills = last_intakes(db, [h.lead_id for h in heads if h.lead_id])
        came_in_by_contact = {
            h.id: ((h.lead_id and fills.get(h.lead_id)) or h.date_added or "") for h in heads
        }
        floor = datetime(1970, 1, 1, tzinfo=timezone.utc)

        # The estimate filter runs on the whole matching set, before the
        # count and the page (2026-10-11: the total used to be every contact
        # and the filter only trimmed the page, so the Dashboard said 2,068).
        if estimate in ("sent", "not_sent"):
            all_leads = [h.lead_id for h in heads if h.lead_id]
            sent_all = _sent_since_intake(db, all_leads) if all_leads else set()
            if all_leads:
                sent_all |= _scheduled_send_state(db, all_leads)[0]
            want = estimate == "sent"
            heads = [h for h in heads if bool(h.lead_id and h.lead_id in sent_all) == want]
            total = len(heads)

        def key(h):
            v = came_in_by_contact[h.id] if sort == "intake" else (h.date_added or "")
            return _dt(v) or floor
        page_ids = [h.id for h in sorted(heads, key=key, reverse=True)[offset:offset + limit]]
        by_id = {r.id: r for r in db.query(Contact).filter(Contact.id.in_(page_ids)).all()} if page_ids else {}
        rows = [by_id[i] for i in page_ids if i in by_id]

        lead_ids = [r.lead_id for r in rows if r.lead_id]
        sent: set[str] = set()
        msg_counts: dict[str, int] = {}
        inbound_counts: dict[str, int] = {}
        talked_counts: dict[str, int] = {}
        voicemail_counts: dict[str, int] = {}
        attempt_counts: dict[str, int] = {}
        stage_by_lead: dict[str, tuple[str, str]] = {}
        # Queued estimates: in flight (counts as sent) vs stalled past its
        # send_at (does not). See _scheduled_send_state.
        scheduled: set[str] = set()
        overdue: set[str] = set()
        refills: dict[str, int] = {}
        stops: set[str] = set()
        dnc: set[str] = set()
        steps: dict[str, dict] = {}

        if lead_ids:
            # The pipeline still matters — it just no longer decides whether
            # somebody exists. Shown as an attribute of the contact.
            from services.pipeline_stages import STAGE_NAME_BY_ID
            from services.pipeline_stages_b import STAGE_NAME_BY_ID_B
            names = {**STAGE_NAME_BY_ID, **STAGE_NAME_BY_ID_B}
            for lid, ver, stage_id in (
                db.query(Lead.id, Lead.pipeline_version, Lead.ghl_pipeline_stage_id)
                .filter(Lead.id.in_(lead_ids)).all()
            ):
                stage_by_lead[lid] = (ver or "", names.get(stage_id or "", ""))

            sent = _sent_since_intake(db, lead_ids)
            refills = intake_counts(db, lead_ids)
            stops, dnc = _stops(db, lead_ids)
            msg_counts = dict(
                db.query(Message.lead_id, func.count(Message.id))
                .filter(Message.lead_id.in_(lead_ids))
                .group_by(Message.lead_id).all()
            )
            inbound_counts = dict(
                db.query(Message.lead_id, func.count(Message.id))
                .filter(Message.lead_id.in_(lead_ids))
                .filter(Message.direction == "inbound")
                .group_by(Message.lead_id).all()
            )
            # Two different questions, two different sources.
            #
            # A recording means we connected and got audio: a conversation.
            # The call poller deliberately skips anything that did not
            # connect, and anything under 5 seconds, so Deepgram is never
            # charged for silence (services/call_poller.py:659-672). Correct
            # for audio, useless for counting effort — no-answers are the
            # bulk of dialling, and they were being thrown away entirely.
            #
            # Every TYPE_CALL message is an attempt, connected or not. 6,190
            # of those exist against 3,117 recordings, and only 4 recordings
            # (0.1%) have no matching message, so this is effectively the
            # complete dial history and needs no new table or backfill.
            talked_counts, voicemail_counts, attempt_counts = _call_tallies(db, lead_ids)
            scheduled, overdue = _scheduled_send_state(db, lead_ids)
            sent |= scheduled
            # Where each one is and what to do next (services/next_step.py).
            from services.next_step import next_steps
            steps = next_steps(db, lead_ids, last_send=_last_send_times(db, lead_ids),
                               scheduled=scheduled, overdue=overdue, stopped=stops | dnc)

        # A&T's rows: already a Sterling customer? (the same phone on a
        # Sterling contact or lead), so nobody copies them over again.
        sterling_phones: set[str] = set()
        if account == "at":
            from services.contact_mirror import at_location_ids
            keys = [r.phone_key for r in rows if r.phone_key]
            if keys:
                at = at_location_ids()
                sterling_phones = {k for (k,) in db.query(Contact.phone_key).filter(
                    Contact.phone_key.in_(keys), ~Contact.ghl_location_id.in_(at)).all()}
                sterling_phones |= {k for (k,) in db.query(Lead.phone_key).filter(
                    Lead.phone_key.in_(keys), or_(Lead.ghl_location_id.is_(None), ~Lead.ghl_location_id.in_(at))).all()}

        out = []
        for r in rows:
            d = r.to_dict()
            if account == "at":
                d["also_sterling"] = bool(r.phone_key and r.phone_key in sterling_phones)
                d["service"] = _service_guess(r.source or "", _tags(r.tags_json))
                d["ghl_url"] = f"https://app.gohighlevel.com/v2/location/{r.ghl_location_id}/contacts/detail/{r.ghl_contact_id}"
            lid = r.lead_id
            # When they last came in, and how many times. A second fill is a
            # new lead again and the row says so.
            d["last_intake_at"] = came_in_by_contact.get(r.id) or r.date_added or ""
            d["intake_count"] = max(1, int(refills.get(lid, 0))) if lid else 1
            d["estimate_sent"] = bool(lid and lid in sent)
            # Three sources of "don't text them", shown apart: GHL's own
            # opt-out (dnd / SMS DND), what they told us ("stop texting me",
            # tagged by the objection scanner), and a number that bounces.
            d["asked_to_stop"] = bool(lid and lid in stops)
            d["texts_bouncing"] = bool(r.dnd_sms and _carrier_error(r.dnd_note))
            d["opted_out"] = bool(r.dnd or (r.dnd_sms and not _carrier_error(r.dnd_note)) or (lid and lid in dnc))
            # Lets the badge say "sending in 10 min" rather than a bare "sent",
            # and flag a stalled send instead of hiding it among the people we
            # genuinely never priced.
            d["estimate_scheduled"] = bool(lid and lid in scheduled)
            d["estimate_send_overdue"] = bool(lid and lid in overdue)
            d["message_count"] = int(msg_counts.get(lid, 0)) if lid else 0
            d["inbound_count"] = int(inbound_counts.get(lid, 0)) if lid else 0
            talked = int(talked_counts.get(lid, 0)) if lid else 0
            voicemails = int(voicemail_counts.get(lid, 0)) if lid else 0
            d["conversation_count"] = talked
            d["voicemail_count"] = voicemails
            d["attempt_count"] = int(attempt_counts.get(lid, 0)) if lid else 0
            # Kept so an older cached bundle doesn't lose the column mid-deploy.
            d["call_count"] = talked
            ver, stage = stage_by_lead.get(lid or "", ("", ""))
            # "contact" means this row exists only because the contact does —
            # nobody ever made an opportunity card for them.
            d["pipeline"] = "" if ver == "contact" else ver
            d["stage"] = stage
            d["next_step"] = steps.get(lid) if lid else None
            out.append(d)

        # (The estimate filter already ran on the whole set above.)

        return {"total": total, "limit": limit, "offset": offset, "contacts": out}
    finally:
        db.close()


def _tags(raw: str | None) -> list[str]:
    try:
        v = json.loads(raw or "[]")
        return [str(t) for t in v] if isinstance(v, list) else []
    except (TypeError, ValueError):
        return []


@router.get("/contacts/stats")
def contact_stats(account: str = Query("sterling"), user: dict = Depends(get_current_user)):
    """Headline counts for the top of the page — the mirror's own scoreboard.

    `estimate_sent` is counted across the whole mirror here (not per page), so
    this is the number to trust when asking how many people have never been
    given a price.
    """
    del user
    db = get_db()
    try:
        scope = lambda q: _account_filter(q, account)  # noqa: E731
        total = scope(db.query(func.count(Contact.id))).scalar() or 0
        with_lead = scope(db.query(func.count(Contact.id))).filter(Contact.lead_id.isnot(None)).scalar() or 0
        no_phone = scope(db.query(func.count(Contact.id))).filter(
            or_(Contact.phone_key == "", Contact.phone_key.is_(None))
        ).scalar() or 0
        # "Do not contact" is everyone who can't be texted on purpose: GHL's
        # own opt-out on any channel, anyone who told us to stop, and the
        # lead flag. The old count read only GHL's all-channel flag, which
        # is set by hand — it said 2 (Alan, 2026-10-09: "I know it's more").
        # Bouncing numbers are counted apart: nobody opted out, the number
        # is just dead.
        stops, dnc = _stops(db, None)
        dnd = 0
        bouncing = 0
        for c_dnd, c_sms, c_note, c_lid in scope(db.query(Contact.dnd, Contact.dnd_sms, Contact.dnd_note, Contact.lead_id)).all():
            if c_dnd or (c_sms and not _carrier_error(c_note)) or (c_lid and (c_lid in stops or c_lid in dnc)):
                dnd += 1
            elif c_sms:
                bouncing += 1

        # Sent since the customer last came in — same rule as the rows, so
        # the headline number can't disagree with the badges underneath it.
        sent_ids = _sent_since_intake(db, None)
        scheduled_ids, overdue_ids = _scheduled_send_state(db, None)
        sent_ids |= scheduled_ids

        linked = [r[0] for r in scope(db.query(Contact.lead_id)).filter(Contact.lead_id.isnot(None)).all()]
        estimate_sent = sum(1 for lid in linked if lid in sent_ids)
        send_overdue = sum(1 for lid in linked if lid in overdue_ids)

        newest = scope(db.query(Contact)).order_by(Contact.date_added.desc().nullslast()).first()
        oldest = scope(db.query(Contact)).order_by(Contact.date_added.asc().nullsfirst()).first()
        last_sync = scope(db.query(func.max(Contact.synced_at))).scalar() or ""

        return {
            "total": total,
            "with_lead": with_lead,
            "without_lead": total - with_lead,
            "estimate_sent": estimate_sent,
            "no_estimate": total - estimate_sent,
            "send_overdue": send_overdue,
            "no_phone": no_phone,
            "dnd": dnd,
            "texts_bouncing": bouncing,
            "newest": (newest.name if newest else ""),
            "oldest": (oldest.name if oldest else ""),
            "last_sync": last_sync,
            "account": account,
        }
    finally:
        db.close()


@router.post("/contacts/sync")
def sync_contacts_endpoint(
    create_leads: bool = Query(True, description="create inert lead rows for contacts that have none, so their texts and calls can be pulled"),
    user: dict = Depends(require_admin),
):
    """Re-mirror the GHL contact list. Synchronous; returns the counts.

    Admin-only and safe to re-run — keyed on the GHL contact id, so a second
    sweep updates in place. Nothing here messages a customer: see
    services/contact_mirror.py:_create_shadow_lead.
    """
    del user
    from services.contact_mirror import sync_all_locations
    return sync_all_locations(create_leads=create_leads)


@router.get("/contacts/accounts")
def contact_accounts(user: dict = Depends(get_current_user)):
    """Which businesses' contacts the dashboard can read, for the tabs."""
    del user
    from services.contact_mirror import at_accounts
    return {"at_connected": bool(at_accounts()), "at_accounts": [label for _, label in at_accounts()]}


def _call_tallies(
    db, lead_ids: list[str]
) -> tuple[dict[str, int], dict[str, int], dict[str, int]]:
    """Per lead: (talked, voicemails, total dials).

    Three questions, and they need three different sources.

    A recording means audio was captured, which is NOT the same as having
    spoken to someone: a call that rings out to voicemail still "completes"
    and still yields audio. 1,200 of 3,098 transcripts are exactly that, so
    recordings are split on `is_voicemail` (services/voicemail.py).

    A dial with no recording never connected at all — the call poller drops
    anything under five seconds or not "completed" so Deepgram is never
    charged for silence. That is half of all dialling.

    Total dials is the **union of call ids**, not the larger of the two
    counts. The two tables are each independently incomplete at any given
    moment, because the message poller and the call poller run on separate
    rotations: Michele Horton had one dial in `messages` and a different
    one in `call_recordings`, so taking a max said 1 when the truth was 2.
    A union is right whichever table is ahead.
    """
    if not lead_ids:
        return {}, {}, {}

    talked: dict[str, int] = {}
    voicemails: dict[str, int] = {}
    # lead_id -> set of distinct call ids, so the same call seen in both
    # tables is counted once.
    dial_ids: dict[str, set[str]] = {}
    # Recordings with no GHL id are in-browser uploads. They have no message
    # behind them and no id to dedupe on, so they are counted separately
    # rather than being dropped or double-counted.
    orphan_recordings: dict[str, int] = {}

    for lid, ghl_call_id, is_vm, way in (
        db.query(CallRecording.lead_id, CallRecording.ghl_call_id, CallRecording.is_voicemail,
                 CallRecording.call_direction)
        .filter(CallRecording.lead_id.in_(lead_ids)).all()
    ):
        if not lid:
            continue
        if is_vm and (way or "") == "inbound":
            pass                    # one they left us, not one of ours
        elif is_vm:
            voicemails[lid] = voicemails.get(lid, 0) + 1
        else:
            talked[lid] = talked.get(lid, 0) + 1
        if (ghl_call_id or "").strip():
            dial_ids.setdefault(lid, set()).add(ghl_call_id)
        else:
            orphan_recordings[lid] = orphan_recordings.get(lid, 0) + 1

    for lid, ghl_message_id in (
        db.query(Message.lead_id, Message.ghl_message_id)
        .filter(Message.lead_id.in_(lead_ids))
        .filter(Message.message_type == "TYPE_CALL").all()
    ):
        if lid and (ghl_message_id or "").strip():
            dial_ids.setdefault(lid, set()).add(ghl_message_id)

    attempts = {
        lid: len(dial_ids.get(lid, ())) + orphan_recordings.get(lid, 0)
        for lid in set(dial_ids) | set(orphan_recordings)
    }
    return talked, voicemails, attempts


def _call_tally(db, lead_id: str) -> dict[str, int]:
    """One lead's tallies, by exactly the rule the list endpoint uses."""
    talked, voicemails, attempts = _call_tallies(db, [lead_id])
    return {
        "conversation_count": int(talked.get(lead_id, 0)),
        "voicemail_count": int(voicemails.get(lead_id, 0)),
        "attempt_count": int(attempts.get(lead_id, 0)),
    }


@router.delete("/contacts/{contact_row_id}")
def delete_contact_everywhere(contact_row_id: str, user: dict = Depends(require_admin)):
    """Delete a contact in GHL and take it off the dashboard.

    Admin only, and GHL first: if GHL won't delete it, nothing changes here.
    GHL removes the contact's conversations and opportunities with it, which
    can't be undone there. On the dashboard the lead is archived, not
    deleted, so its history stays (see contact_mirror.remove_deleted_contact).
    """
    from services.contact_mirror import remove_deleted_contact
    from services.ghl import delete_contact
    db = get_db()
    try:
        c = db.query(Contact).filter(Contact.id == contact_row_id).first()
        if not c:
            raise HTTPException(status_code=404, detail="Contact not found")
        if not delete_contact(c.ghl_contact_id, c.ghl_location_id or None):
            raise HTTPException(status_code=502, detail="GHL didn't delete the contact. Nothing was changed.")
        lead = db.query(Lead).filter(Lead.ghl_contact_id == c.ghl_contact_id).first()
        who = (user or {}).get("name") or (user or {}).get("sub") or ""
        remove_deleted_contact(db, c, lead, reason=f"Contact deleted from the dashboard by {who}", actor=who)
        return {"ok": True, "lead_archived": bool(lead)}
    finally:
        db.close()


@router.post("/contacts/{lead_id}/refresh")
def refresh_contact_history(lead_id: str, user: dict = Depends(get_current_user)):
    """Pull one customer's texts and calls from GHL right now.

    Both pollers walk every lead in rotation — messages 60 leads every five
    minutes, calls 160 every ten — so a lead waits its turn. Measured across
    1,984 active leads on 2026-10-04: median 114 minutes for messages and 76
    for calls, worst case over four hours. Fine for analytics, useless the
    moment you have just rung somebody and want to see that you rang them.

    This is the override for the one customer in front of you: about four GHL
    requests. The pollers spend roughly 17,000 requests a day against a
    200,000 cap (services/poller.py:760), so there is ample room to press it.

    Messages are synced *before* calls, and that order matters. A voicemail
    leaves a TYPE_CALL message but no recording, so the message sync is the
    only thing that can make an unanswered call visible at all.
    """
    del user
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(404, "No lead for this contact yet — nothing to pull")
        if not (lead.ghl_contact_id or "").strip():
            raise HTTPException(400, "This contact has no GHL id, so there is nothing to pull")

        synced_messages = 0
        errors: list[str] = []
        try:
            from services.poller import _sync_messages_for_lead
            synced_messages = _sync_messages_for_lead(db, lead)
            lead.messages_checked_at = _now()
            db.commit()
        except Exception as e:
            db.rollback()
            logger.error(f"Refresh: message sync failed for {lead_id}: {e}")
            errors.append(f"texts: {e}")

        new_recordings = 0
        try:
            from services.call_poller import _ingest_calls_for_lead
            stats = _ingest_calls_for_lead(db, lead)
            new_recordings = int(stats.get("new_recordings", 0))
            lead.calls_checked_at = _now()
            db.commit()
        except Exception as e:
            db.rollback()
            logger.error(f"Refresh: call ingest failed for {lead_id}: {e}")
            errors.append(f"calls: {e}")

        return {
            "lead_id": lead_id,
            "new_messages": synced_messages,
            "new_recordings": new_recordings,
            "errors": errors,
            **_call_tally(db, lead_id),
        }
    finally:
        db.close()


# ── Spam (Alan, 2026-12-21): services/spam_filter.py ─────────────────────

class _SpamIds(BaseModel):
    ids: list[str] = []


class _SpamScan(BaseModel):
    account: str = "sterling"


class _SpamSwitch(BaseModel):
    on: bool


@router.get("/spam")
def spam_overview(user: dict = Depends(require_admin)):
    """The review list (old contacts waiting for Alan), what was deleted lately,
    the automatic switch and any scan running."""
    from services import spam_filter
    db = get_db()
    try:
        return {"review": spam_filter.review(db), "deleted": spam_filter.deleted(db, 200),
                "on": spam_filter.is_on(db), "scan": spam_filter.scan_state()}
    finally:
        db.close()


@router.post("/spam/delete")
def spam_delete(body: _SpamIds, user: dict = Depends(require_admin)):
    """Delete the ticked contacts from GoHighLevel (safety checks still apply)."""
    from services import spam_filter
    who = (user or {}).get("name") or (user or {}).get("sub") or "admin"
    results = spam_filter.delete_many(body.ids[:300], by=who)
    return {"results": results, "deleted": sum(1 for r in results if r["ok"])}


@router.post("/spam/keep")
def spam_keep(body: _SpamIds, user: dict = Depends(require_admin)):
    """Not spam: off the list, never suggested again."""
    from services import spam_filter
    db = get_db()
    try:
        return {"kept": spam_filter.keep(db, body.ids)}
    finally:
        db.close()


@router.post("/spam/scan")
def spam_scan(body: _SpamScan, user: dict = Depends(require_admin)):
    """Read every non-lead contact in one account; spam goes on the review list."""
    from config import get_settings
    from services import spam_filter
    from services.contact_mirror import at_accounts
    if body.account == "at":
        locs = [loc for loc, _ in at_accounts()]
        if not locs:
            raise HTTPException(status_code=400, detail="A&T's GoHighLevel isn't connected")
        loc = locs[0]
    else:
        loc = get_settings().ghl_location_id
    return {"started": spam_filter.scan_soon(loc), "scan": spam_filter.scan_state()}


@router.post("/spam/switch")
def spam_switch(body: _SpamSwitch, user: dict = Depends(require_admin)):
    from database import SystemConfig
    from services import spam_filter
    db = get_db()
    try:
        SystemConfig.set(db, spam_filter.SWITCH, "true" if body.on else "false")
        return {"on": spam_filter.is_on(db)}
    finally:
        db.close()
