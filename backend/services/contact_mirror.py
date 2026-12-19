"""
Mirror the GHL contact list into `contacts`.

Why this exists
---------------
Lead intake walks *opportunity cards* (services/poller.py), so a GHL contact
with no card in one of the two polled pipelines never became a row anywhere.
On 2026-09-29 that was 469 of 1,972 contacts — 24% of the customer base
invisible to every list, audit and queue in the dashboard.

So `leads` is a subset, and "who has no estimate?" could not be answered from
it. This module makes the complete set available: one row per GHL contact, in
GHL's own order, with a link to the pipeline row when there is one.

Rules
-----
GHL is the system of record. Every sweep overwrites the mirror from GHL,
**including the name** — if a name was fixed in GHL, the linked lead is
renamed to match.

One row per person. A contact is matched to an existing lead by GHL contact id
first, then by phone (last 10 digits), so somebody re-created in a newer GHL
account attaches to the lead they already had instead of doubling up.
"""
from __future__ import annotations
import json

from services.lead_channel import classify as classify_channel
import logging
import threading
import uuid
from datetime import datetime, timezone

from config import get_settings
from database import get_db, Contact, Lead
from services.ghl import get_contacts
from services.form_answers import merge_answers, CUSTOMER_ONLY
from services.identity import stamp_lead_keys
from services.name_match import phone_key

logger = logging.getLogger(__name__)

# Marker values for the lead rows this module creates. Every existing
# lead-facing view filters on pipeline_version in ("v2", "v2b") — the two
# Sterling boards, the Hit List (api/daily_tasks.py:159) and the call list
# (api/call_list.py:209) — so "contact" keeps these rows out of all of them
# while still letting the message and call pollers, which key off Lead, pull
# their history.
#
# STATUS_CONTACT matters just as much: the nudge loop selects on
# `status in ("new","estimated")` with no version filter
# (services/nudge.py:42), so importing 469 people as "new" would fire 469
# nudges. "contact" is invisible to it.
PIPELINE_VERSION_CONTACT = "contact"
STATUS_CONTACT = "contact"
KANBAN_CONTACT = "contact"

# One writer at a time. The 5-minute full sweep and the 30-second newest-
# contacts check both save contacts and can make a lead for a new one; run
# side by side they could each make a lead for the same new person.
_SYNC_LOCK = threading.Lock()

# The quick check reads this many of GHL's newest contacts. A burst bigger
# than this in 30 seconds is still caught by the next full sweep.
NEWEST_BATCH = 20


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _full_name(c: dict) -> str:
    """GHL's own display name, falling back to the raw name parts.

    `contactName` is lowercased by GHL ("amy may"); the *Raw fields keep what
    was actually typed ("Amy May"), so prefer those and only fall back to the
    lowercased field when they are missing.
    """
    first = (c.get("firstNameRaw") or c.get("firstName") or "").strip()
    last = (c.get("lastNameRaw") or c.get("lastName") or "").strip()
    joined = " ".join(p for p in (first, last) if p).strip()
    return joined or (c.get("contactName") or c.get("name") or "").strip()


def sms_dnd(c: dict) -> tuple[bool, str]:
    """GHL's per-channel opt-out for texts: dndSettings.SMS.status "active",
    with GHL's note on why ("Updated by Alan Bonner at…" or a Twilio
    error). The all-channel `dnd` flag is separate and set by hand."""
    sms = (c.get("dndSettings") or {}).get("SMS") or {}
    return (str(sms.get("status") or "").lower() == "active", str(sms.get("message") or "")[:200])


def _carrier_error(note: str) -> bool:
    return bool(note) and ("TWILIO" in note.upper() or "ERROR" in note.upper())


def _address(c: dict) -> str:
    return (c.get("address1") or "").strip()


def _pick_lead_by_phone(db, pk: str) -> Lead | None:
    """The lead a phone number should attach to when several share it.

    110 of 1,899 leads shared a phone with another row on the day this was
    written (re-submitted forms, the same customer across two GHL accounts).
    Newest-created wins: that is the record the pipeline has been working, and
    linking to a stale twin would point the contact list at a dead row.
    """
    if not pk:
        return None
    return (
        db.query(Lead)
        .filter(Lead.phone_key == pk)
        .order_by(Lead.created_at.desc())
        .first()
    )


def _create_shadow_lead(db, c: dict, cid: str, loc: str, label: str,
                        name: str, phone: str) -> Lead:
    """A lead row for a contact that has none, so their history can be pulled.

    The message and call pollers both iterate `Lead`, so a contact without a
    lead row can never have its texts or calls fetched. This creates the row
    they were missing.

    Deliberately inert. It is stamped with the "contact" markers above so it
    stays out of every board, the Hit List, the call list and the nudge loop,
    and this function does NOT:

      * create an Estimate (the opportunity path does; nothing here should
        put a price on a lead nobody has looked at)
      * call followup_engine.on_lead_created (that enrols sequences, which
        SEND TEXTS — importing a contact must never message them)
      * notify anyone

    Importing history must be silent. 469 people getting an automated text
    because they were backfilled would be far worse than the gap this fixes.
    """
    lead = Lead(
        id=str(uuid.uuid4()),
        ghl_contact_id=cid,
        ghl_location_id=loc,
        location_label=label,
        contact_name=name,
        contact_phone=phone,
        contact_email=(c.get("email") or "").strip(),
        address=_address(c),
        zip_code=(c.get("postalCode") or "").strip(),
        service_type="fence_staining",
        status=STATUS_CONTACT,
        kanban_column=KANBAN_CONTACT,
        priority="MEDIUM",
        pipeline_version=PIPELINE_VERSION_CONTACT,
        division="fence",
        lead_source="contact_mirror",
        form_data="{}",
        ghl_created_at=(c.get("dateAdded") or "").strip(),
        dashboard_synced_at=_now(),
        created_at=(c.get("dateAdded") or "").strip() or _now(),
        updated_at=_now(),
        # GHL's own opt-out, any channel. Mirrored onto the lead so the send
        # endpoint's do_not_contact check covers these rows from the moment
        # they exist, rather than only after someone replies "stop" to us.
        do_not_contact=bool(c.get("dnd")) or (sms_dnd(c)[0] and not _carrier_error(sms_dnd(c)[1])),
    )
    stamp_lead_keys(lead)
    db.add(lead)
    return lead


def at_accounts() -> list[tuple[str, str]]:
    """A&T's GHL accounts that have a token: [(location id, label)]."""
    s = get_settings()
    g = lambda k: getattr(s, k, "") or ""  # noqa: E731
    out = []
    if g("ghl_location_id_at") and g("ghl_api_key_at"):
        out.append((g("ghl_location_id_at"), "A&T's"))
    if g("ghl_location_id_at_woodlands") and g("ghl_api_key_at_woodlands"):
        out.append((g("ghl_location_id_at_woodlands"), "A&T's Woodlands"))
    return out


def at_location_ids() -> set[str]:
    """Every A&T's GHL account id, token or not: a contact or lead from one
    of these is A&T's, never Sterling's."""
    s = get_settings()
    return {x for x in (getattr(s, "ghl_location_id_at", ""), getattr(s, "ghl_location_id_at_woodlands", "")) if x}


def _upsert_contacts(db, fetched: list[dict], loc: str, location_label: str, started: str,
                     stats: dict, renamed: list[dict], *, create_leads: bool,
                     own_leads_only: bool) -> None:
    """Save each fetched GHL contact into the mirror (and link or make its
    lead). Shared by the full sweep and the quick newest-contacts check, so
    a contact saved either way ends up exactly the same."""
    for c in fetched:
        cid = (c.get("id") or "").strip()
        if not cid:
            stats["errors"] += 1
            continue
        try:
            phone = (c.get("phone") or "").strip()
            pk = phone_key(phone)
            name = _full_name(c)
            if not pk:
                stats["no_phone"] += 1

            # ── Link to a pipeline row ────────────────────────────
            # GHL id is exact. Phone is the fallback that stops the
            # same person existing twice; it needs a real 10-digit
            # key, or every contact without a phone would match every
            # other one.
            lead = db.query(Lead).filter(Lead.ghl_contact_id == cid).first()
            link_method = ""
            if lead:
                link_method = "ghl_id"
                stats["linked_by_ghl_id"] += 1
            elif own_leads_only:
                stats["no_lead"] += 1
            else:
                lead = _pick_lead_by_phone(db, pk)
                if lead:
                    link_method = "phone"
                    stats["linked_by_phone"] += 1
                else:
                    stats["no_lead"] += 1
                    if create_leads:
                        lead = _create_shadow_lead(
                            db, c, cid, loc, location_label, name, phone
                        )
                        link_method = "created"
                        stats["leads_created"] += 1

            # ── GHL wins on the name ──────────────────────────────
            # Only when GHL actually has one: an empty GHL name must
            # never blank out a name somebody typed on the dashboard.
            if lead and not own_leads_only and name and (lead.contact_name or "").strip() != name:
                renamed.append({
                    "lead_id": lead.id,
                    "from": lead.contact_name or "",
                    "to": name,
                })
                lead.contact_name = name
                lead.updated_at = _now()
                # name_key/phonetic_key are derived from the name, so the
                # voice + duplicate matchers go stale unless re-stamped.
                stamp_lead_keys(lead)
                stats["names_corrected"] += 1

            row = db.query(Contact).filter(Contact.ghl_contact_id == cid).first()
            if row is None:
                row = Contact(
                    id=str(uuid.uuid4()),
                    ghl_contact_id=cid,
                    first_synced_at=started,
                )
                db.add(row)
                stats["created"] += 1
            else:
                stats["updated"] += 1

            row.ghl_location_id = loc
            row.name = name
            row.first_name = (c.get("firstNameRaw") or c.get("firstName") or "").strip()
            row.last_name = (c.get("lastNameRaw") or c.get("lastName") or "").strip()
            row.phone = phone
            row.phone_key = pk
            row.email = (c.get("email") or "").strip()
            row.address = _address(c)
            row.city = (c.get("city") or "").strip()
            row.state = (c.get("state") or "").strip()
            row.postal_code = (c.get("postalCode") or "").strip()
            row.country = (c.get("country") or "").strip()
            row.source = (c.get("source") or "").strip()
            row.contact_type = (c.get("type") or "").strip()
            src = classify_channel(c)
            row.channel = src["channel"]
            row.ad_campaign, row.ad_campaign_id = src["campaign"], src["campaign_id"]
            row.ad_set, row.ad_set_id = src["ad_set"], src["ad_set_id"]
            row.ad_name, row.ad_id = src["ad"], src["ad_id"]
            row.tags_json = json.dumps(c.get("tags") or [])
            row.dnd = bool(c.get("dnd"))
            row.dnd_sms, row.dnd_note = sms_dnd(c)
            # A customer who opted out in GHL must not be texted from
            # here either. Only ever set, never cleared: a flag someone
            # set on the dashboard is not GHL's to undo.
            if lead and not own_leads_only and (row.dnd or (row.dnd_sms and not _carrier_error(row.dnd_note))) and not lead.do_not_contact:
                lead.do_not_contact = True
                lead.updated_at = _now()
            # The customer's own answers ("Repairs?", "sides?") ride on
            # the contact, not the opportunity, so a refill from someone
            # the poller no longer watches still reaches the lead page.
            # Customer-only fields: nothing an estimator typed is touched.
            if lead and not own_leads_only and c.get("customFields"):
                try:
                    fd = json.loads(lead.form_data or "{}")
                    fd = fd if isinstance(fd, dict) else None
                except Exception:
                    fd = None
                if fd is not None and merge_answers(fd, c.get("customFields") or [], loc, only=CUSTOMER_ONLY):
                    lead.form_data = json.dumps(fd)
                    lead.updated_at = _now()
                    stats["answers_refreshed"] += 1
            row.date_added = (c.get("dateAdded") or "").strip()
            row.date_updated = (c.get("dateUpdated") or "").strip()
            row.lead_id = lead.id if lead else None
            row.link_method = link_method
            row.synced_at = started
            db.commit()
        except Exception as e:
            db.rollback()
            stats["errors"] += 1
            logger.error(f"contact mirror: failed on contact {cid}: {e}")


def _new_stats(loc: str, fetched: int) -> dict:
    return {
        "location_id": loc,
        "fetched": fetched,
        "created": 0,
        "updated": 0,
        "linked_by_ghl_id": 0,
        "linked_by_phone": 0,
        "no_lead": 0,
        "leads_created": 0,
        "names_corrected": 0,
        "answers_refreshed": 0,
        "no_phone": 0,
        "errors": 0,
    }


def sync_contacts(location_id: str | None = None, location_label: str = "",
                  create_leads: bool = True, own_leads_only: bool = False) -> dict:
    """Pull every GHL contact for one location into `contacts`.

    Returns counts. Safe to re-run: keyed on `ghl_contact_id`, so a second
    sweep updates in place rather than inserting again.

    `own_leads_only` (A&T's accounts): a contact links only to a lead made
    from that same GHL contact, never to a Sterling lead by phone, and
    nothing on any lead is changed (name, opt-out, form answers). The A&T's
    Contacts tab reads; it doesn't write into Sterling's pipeline.
    """
    settings = get_settings()
    loc = location_id or settings.ghl_location_id
    if not loc:
        return {"error": "no GHL location configured", "fetched": 0}

    started = _now()
    try:
        fetched = get_contacts(loc)
    except Exception as e:
        # Deliberately not swallowed. A short read would look like contacts
        # were deleted in GHL, and the caller must be able to tell the
        # difference between "nothing changed" and "we could not read".
        logger.error(f"contact mirror: GHL read failed for {loc}: {e}")
        return {"error": f"GHL read failed: {e}", "fetched": 0}

    stats = _new_stats(loc, len(fetched))
    renamed: list[dict] = []

    db = get_db()
    try:
        with _SYNC_LOCK:
            _upsert_contacts(db, fetched, loc, location_label, started, stats, renamed,
                             create_leads=create_leads, own_leads_only=own_leads_only)

        # Rows we hold that this sweep did not see. `synced_at` doubles as the
        # freshness marker, so no extra column is needed to spot them: either
        # they were deleted in GHL or the read was short. Reported, never
        # auto-deleted — a bad read must not silently empty the mirror.
        stale = (
            db.query(Contact)
            .filter(Contact.ghl_location_id == loc)
            .filter((Contact.synced_at < started) | (Contact.synced_at.is_(None)))
            .count()
        )
        stats["not_seen_this_sweep"] = stale
        # Deleted in GHL → off the dashboard, but only once GHL confirms it.
        if stale and stats["fetched"]:
            try:
                stats["deleted_in_ghl"] = reconcile_deleted(db, loc, started)
            except Exception as e:
                db.rollback()
                logger.error(f"contact mirror: deletion check failed: {e}")
        stats["renamed"] = renamed[:50]
        stats["finished_at"] = _now()
        logger.info(
            f"contact mirror {location_label or loc}: fetched {stats['fetched']}, "
            f"created {stats['created']}, updated {stats['updated']}, "
            f"no lead {stats['no_lead']}, names corrected {stats['names_corrected']}"
        )
        return stats
    finally:
        db.close()


def remove_deleted_contact(db, contact: "Contact | None", lead: "Lead | None", *, reason: str, actor: str = "") -> None:
    """A contact is gone from GHL: take it off the dashboard.

    The contacts-list row (a mirror copy) is deleted. The lead is ARCHIVED,
    not deleted — its estimates, texts, calls and payments are history the
    numbers depend on, and an archived lead can be restored. It drops off
    the boards, the Hit List and the call list like any archived lead."""
    from services.activity_log import log_event
    now = _now()
    if lead is not None:
        lead.status = "archived"
        lead.kanban_column = "archived"
        lead.updated_at = now
        log_event(lead.id, "contact_deleted", reason, {"by": actor})
    if contact is not None:
        db.delete(contact)
    db.commit()


# More than this many contacts missing in one sweep looks like a short read,
# not a clean-up in GHL — so nothing is removed and it is logged instead.
MAX_DELETIONS_PER_SWEEP = 25


def reconcile_deleted(db, loc: str, started: str) -> dict:
    """Contacts this sweep didn't see: ask GHL about each one, and remove only
    those GHL confirms are deleted. A contact GHL can't answer for stays."""
    from services.ghl import contact_status
    stale = (
        db.query(Contact)
        .filter(Contact.ghl_location_id == loc)
        .filter((Contact.synced_at < started) | (Contact.synced_at.is_(None)))
        .all()
    )
    out = {"missing": len(stale), "removed": 0, "kept": 0, "skipped": False}
    if len(stale) > MAX_DELETIONS_PER_SWEEP:
        out["skipped"] = True
        logger.warning(f"contact mirror: {len(stale)} contacts missing in one sweep — not removing any (looks like a short read)")
        return out
    for c in stale:
        if contact_status(c.ghl_contact_id, loc) != "deleted":
            out["kept"] += 1
            continue
        lead = db.query(Lead).filter(Lead.ghl_contact_id == c.ghl_contact_id).first()
        remove_deleted_contact(db, c, lead, reason=f"Contact deleted in GHL ({c.name or c.phone})", actor="ghl")
        out["removed"] += 1
    return out


def sync_newest(location_id: str, location_label: str = "", *, create_leads: bool = True,
                own_leads_only: bool = False, n: int = NEWEST_BATCH) -> dict:
    """Save GHL's newest few contacts right away (Alan, 2026-12-19).

    The full sweep runs every 5 minutes, so a new lead could take up to ~5½
    minutes to reach the dashboard. On 12/19 a lead was called in that gap
    while the Contacts list still showed the lead before it, and the
    voicemail gave the wrong customer's address. This runs every 30 seconds
    and reads one page of the newest contacts (one GHL request), saving
    them exactly as the full sweep would.

    Never removes anything: it sees only the newest few, so "not in this
    read" means nothing here. If the full sweep is busy, this round is
    skipped; the sweep saves them anyway.
    """
    from services.ghl import newest_contacts
    if not location_id:
        return {"error": "no GHL location configured", "fetched": 0}
    if not _SYNC_LOCK.acquire(blocking=False):
        return {"skipped": "full sweep running", "fetched": 0}
    try:
        started = _now()
        try:
            fetched = newest_contacts(location_id, n)
        except Exception as e:
            logger.warning(f"contact mirror (newest): GHL read failed for {location_id}: {e}")
            return {"error": f"GHL read failed: {e}", "fetched": 0}
        stats = _new_stats(location_id, len(fetched))
        renamed: list[dict] = []
        db = get_db()
        try:
            _upsert_contacts(db, fetched, location_id, location_label, started, stats, renamed,
                             create_leads=create_leads, own_leads_only=own_leads_only)
        finally:
            db.close()
        if stats["created"]:
            logger.info(f"contact mirror (newest) {location_label or location_id}: {stats['created']} new contact(s)")
        return stats
    finally:
        _SYNC_LOCK.release()


def sync_newest_all_locations() -> dict:
    """The quick newest-contacts check for every account, set up the same way
    as sync_all_locations (Sterling makes leads; A&T's only fill their tab)."""
    settings = get_settings()
    out: dict = {}
    if settings.ghl_location_id:
        out["location_1"] = sync_newest(settings.ghl_location_id, settings.ghl_location_1_label)
    for loc, label in at_accounts():
        out[label] = sync_newest(loc, label, create_leads=False, own_leads_only=True)
    return out


def sync_all_locations(create_leads: bool = True) -> dict:
    """Mirror every GHL location the app is configured for.

    Sterling's account (location 1) feeds the pipeline. A&T's Pressure
    Washing accounts are mirrored too, once their tokens are in Railway
    (Alan, 2026-10-23): they are NOT closed, their forms take fence staining
    and pressure washing leads every day. They fill the A&T's Contacts tab
    only: no leads are made, nothing on a Sterling lead is touched.
    """
    settings = get_settings()
    out: dict = {}
    if settings.ghl_location_id:
        out["location_1"] = sync_contacts(
            settings.ghl_location_id,
            settings.ghl_location_1_label,
            create_leads=create_leads,
        )
    else:
        out["error"] = "ghl_location_id is not configured"
    for loc, label in at_accounts():
        out[label] = sync_contacts(loc, label, create_leads=False, own_leads_only=True)
    return out
