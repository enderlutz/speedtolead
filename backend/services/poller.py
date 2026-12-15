"""
Background GHL pipeline poller — syncs leads from the
"FENCE STAINING NEW AUTOMATION FLOW" pipeline, only from specific stages.
"""
from __future__ import annotations
import uuid
import json
import logging
import threading
from datetime import datetime, timezone, timedelta
import clock
from config import get_settings
from database import get_db, Lead, Estimate, Message
from services.ghl import get_pipelines, get_opportunities, get_contact, get_conversations, get_conversation_messages
from services.estimator import calculate_estimate, parse_priority, determine_kanban_column
from services.notifications import notify_new_lead
from services.email_fix import clean_email
from services.event_bus import publish

logger = logging.getLogger(__name__)

# Pipeline name to match (case-insensitive)
TARGET_PIPELINE = "fence staining new automation flow"

# Stages to pull from (case-insensitive) → priority mapping.
# New GHL pipeline uses "HOT LEAD_SEND ESTIMATE" (underscore). The other 13 stages
# downstream (Estimate Sent, Closed, etc.) get populated by drag-and-drop on the
# kanban (which pushes back to GHL via update_opportunity_stage).
TARGET_STAGES = {
    "new lead": "MEDIUM",
    "hot lead_send estimate": "HOT",
}

# Backward-move guard. The poller only queries the two pre-send stages above,
# so every opp it syncs is reported by GHL as "New Lead" or "Hot Lead". When we
# send an estimate (with OR without the GHL tag) we move the lead to ESTIMATE
# SENT locally AND push the opp to GHL. On the no-tag path there's no GHL
# workflow to move the opp for us, so if our direct push lags/fails the opp is
# still sitting in its pre-send stage — and a naive sync would drag the lead
# right back out of the Estimate Sent column. Rule: never let a poll move a
# lead BACKWARD across the estimate-sent line. Instead re-assert our post-send
# stage to GHL (self-heal) so GHL converges. Bounded to the 24h window after
# the lead's last local change so we still defer to genuine manual GHL edits.
from dataclasses import dataclass
from services.pipeline_stages import V2_STAGE_IDS_IN_ORDER, STAGE_NAME_BY_ID
from services.pipeline_stages_b import (
    V2B_STAGE_IDS_IN_ORDER, STAGE_NAME_BY_ID_B, PIPELINE_VERSION_B,
    ESTIMATE_SENT_STAGE_ID_B,
)
_STAGE_ORDER: dict[str, int] = {sid: i for i, (sid, _) in enumerate(V2_STAGE_IDS_IN_ORDER)}
_ESTIMATE_SENT_STAGE_ID = "dc3600f2-009b-4075-95fa-786823131416"
_ESTIMATE_SENT_ORDER = _STAGE_ORDER.get(_ESTIMATE_SENT_STAGE_ID, 4)
_STAGE_ORDER_B: dict[str, int] = {sid: i for i, (sid, _) in enumerate(V2B_STAGE_IDS_IN_ORDER)}
_ESTIMATE_SENT_ORDER_B = _STAGE_ORDER_B.get(ESTIMATE_SENT_STAGE_ID_B, 6)
_SELF_HEAL_WINDOW = timedelta(hours=24)


@dataclass(frozen=True)
class _PipelineCfg:
    """Per-pipeline knobs for the poller so one code path serves both the
    fence pipeline (A) and STERLING (B). Defaults everywhere = A, so A's
    behavior is unchanged."""
    name: str                      # case-insensitive substring matched against GHL pipeline names
    version: str                   # pipeline_version stamped on created leads
    brand: str                     # on_lead_created brand key (controls sequence enrollment)
    board_label: str               # human board name for new-lead alerts
    stage_order: dict              # stage_id -> index, for the backward-move guard
    estimate_sent_order: int       # index of the "estimate sent" stage
    stage_name_by_id: dict         # id -> name, for log messages
    division: str = "fence"        # company division these leads belong to (fence | brick)
    pipeline_id: str = ""          # exact GHL pipeline id; when set it wins over the name match


_CFG_A = _PipelineCfg(
    name=TARGET_PIPELINE, version="v2", brand="sterling",
    board_label="Sterling Leads A", stage_order=_STAGE_ORDER,
    estimate_sent_order=_ESTIMATE_SENT_ORDER, stage_name_by_id=STAGE_NAME_BY_ID,
)
# STERLING (B) — same Cypress location, different pipeline. brand="sterling_b"
# so B leads never enroll in A's "sterling" follow-up sequences.
_CFG_B = _PipelineCfg(
    name="sterling", version=PIPELINE_VERSION_B, brand="sterling_b",
    board_label="Sterling Leads B", stage_order=_STAGE_ORDER_B,
    estimate_sent_order=_ESTIMATE_SENT_ORDER_B, stage_name_by_id=STAGE_NAME_BY_ID_B,
)
# TOTAL (sales sprint 2026-12-01, WS-BE3) — the one 5-stage sales board.
# Matched by its exact pipeline id, so the name "TOTAL" can never be confused
# with A ("fence staining new automation flow") or B (name contains
# "sterling"). Leads created from TOTAL cards are pipeline_version "v3".
from services.pipeline_stages import (  # noqa: E402
    TOTAL_PIPELINE_ID, TOTAL_PIPELINE_NAME, TOTAL_STAGE_IDS_IN_ORDER,
    TOTAL_STAGE_NAME_BY_ID, PIPELINE_VERSION_TOTAL, TOTAL_STAGE_ESTIMATE_SENT,
)
_STAGE_ORDER_TOTAL: dict[str, int] = {sid: i for i, (sid, _) in enumerate(TOTAL_STAGE_IDS_IN_ORDER)}
_CFG_TOTAL = _PipelineCfg(
    name=TOTAL_PIPELINE_NAME, version=PIPELINE_VERSION_TOTAL, brand="sterling",
    board_label="Sales board (Sterling Sales)", stage_order=_STAGE_ORDER_TOTAL,
    estimate_sent_order=_STAGE_ORDER_TOTAL.get(TOTAL_STAGE_ESTIMATE_SENT, 2),
    stage_name_by_id=TOTAL_STAGE_NAME_BY_ID, pipeline_id=TOTAL_PIPELINE_ID,
)
# Leads that belong to one board and must never be touched by another pass.
_BOARD_VERSIONS = ("v2", "v2b", PIPELINE_VERSION_TOTAL)


def _total_sync_on() -> bool:
    """The TOTAL pass runs only once the dashboard owns leads (or the
    `total_pipeline_sync_on` system_config switch is on), so with every
    switch off the poller makes exactly today's GHL calls."""
    from database import SystemConfig
    db = get_db()
    try:
        from services import sales_flags
        if sales_flags.is_on(db, sales_flags.DASHBOARD_OWNS_NEW_LEADS):
            return True
        raw = SystemConfig.get(db, "total_pipeline_sync_on", "false")
        return str(raw or "").strip().lower() in ("1", "true", "on", "yes")
    except Exception:  # noqa: BLE001 - fail safe: no extra pass
        return False
    finally:
        db.close()


def _is_backward_across_send(current_stage_id: str, incoming_stage_id: str, cfg: "_PipelineCfg" = _CFG_A) -> bool:
    """True when GHL wants to pull a post-send lead back to a pre-send stage."""
    cur = cfg.stage_order.get(current_stage_id or "", -1)
    inc = cfg.stage_order.get(incoming_stage_id or "", -1)
    return cur >= cfg.estimate_sent_order and 0 <= inc < cfg.estimate_sent_order

# The field resolver lives in services/form_answers.py (2026-10-09): it
# names a field by its GHL key before guessing from the value. Re-exported
# so nothing that imported it from here breaks.
from services.form_answers import (  # noqa: E402,F401
    resolve_custom_fields, merge_answers, invalidate_field_mapping_cache,
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _find_pipeline_and_stages(location_id: str, cfg: "_PipelineCfg" = _CFG_A) -> tuple[str | None, dict[str, str]]:
    """Find the target pipeline ID and stage IDs for the target stages.
    Uses cached pipeline IDs from env vars when available to avoid rate-limited API calls."""
    settings = get_settings()

    # Check if we have a cached pipeline ID for this location. The cached IDs
    # in settings are the FENCE pipeline (A) only, so this fallback applies to
    # cfg A; B (and any other pipeline) always resolves by name.
    cached_pid = ""
    if cfg.name == TARGET_PIPELINE:
        if location_id == settings.ghl_location_id and settings.ghl_pipeline_id:
            cached_pid = settings.ghl_pipeline_id
        elif location_id == settings.ghl_location_id_2 and settings.ghl_pipeline_id_2:
            cached_pid = settings.ghl_pipeline_id_2

    pipelines = get_pipelines(location_id)

    # If API call failed but we have a cached pipeline ID, use it directly
    if not pipelines and cached_pid:
        logger.info(f"Poller: using cached pipeline ID {cached_pid} (API returned empty)")
        # We still need stage IDs — fetch opportunities for all stages using search
        return cached_pid, {}

    # Phase 2B (2026-12-02): "Sterling Sales" contains "sterling", so B's name
    # match could pick it up instead of "STERLING" depending on the order GHL
    # lists pipelines. Name matches never take the Sterling Sales pipeline
    # (only an exact-id config does), and an exact name beats a substring.
    if not cfg.pipeline_id:
        from services.pipeline_stages import SALES_PIPELINE_ID
        pipelines = [p for p in pipelines if p.get("id") != SALES_PIPELINE_ID]
        pipelines = sorted(pipelines, key=lambda p: (p.get("name") or "").lower().strip() != cfg.name)
    for p in pipelines:
        name = (p.get("name") or "").lower().strip()
        if (p.get("id") == cfg.pipeline_id) if cfg.pipeline_id else (cfg.name in name):
            pipeline_id = p.get("id", "")
            stages = p.get("stages", [])
            # Return ALL stages so existing leads get their stage re-synced
            # no matter where they currently sit in the pipeline. The
            # create-new-lead branch downstream still gates on TARGET_STAGES
            # so we don't accidentally pull Closed Lost into the dashboard.
            stage_map: dict[str, str] = {}
            for s in stages:
                sname = (s.get("name") or "").lower().strip()
                if sname:
                    stage_map[sname] = s.get("id", "")
            return pipeline_id, stage_map
    return None, {}


def _sync_location(location_id: str, label: str, cfg: "_PipelineCfg" = _CFG_A,
                   only_contact: str | None = None):
    """Sync leads from one GHL pipeline (cfg) for one GHL location.

    only_contact: pull just that one person's card (one GHL call instead of
    every page of every stage). A new form fill lands in seconds this way
    (Alan, 2026-10-21: Linda Crump took 3 minutes to show up)."""
    import time

    if not location_id:
        return

    db = get_db()
    try:
        # Retry pipeline fetch up to 3 times with backoff (handles 429s)
        pipeline_id, stage_map = None, {}
        for attempt in range(3):
            pipeline_id, stage_map = _find_pipeline_and_stages(location_id, cfg)
            if pipeline_id:
                break
            logger.warning(f"Poller: pipeline not found for {label}/{cfg.name}, attempt {attempt + 1}/3, retrying in {5 * (attempt + 1)}s...")
            time.sleep(5 * (attempt + 1))

        if not pipeline_id:
            logger.warning(f"Poller: pipeline '{cfg.name}' not found for {label} after 3 attempts")
            return

        logger.info(f"Poller: found pipeline for {label}, stages: {list(stage_map.keys())}")

        new_count = 0
        error_count = 0

        # If no stage map (API was rate limited but we have cached pipeline ID),
        # fetch all opportunities from the pipeline without stage filter
        if not stage_map:
            stage_map = {"all": ""}

        contact_opps = (get_opportunities(location_id, pipeline_id, None, contact_id=only_contact)
                        if only_contact else None)
        if contact_opps is not None:
            # Keep only that person's card even if GHL ignored the filter.
            contact_opps = [o for o in contact_opps
                            if (o.get("contact", {}) or {}).get("id") == only_contact
                            or o.get("contactId") == only_contact]
            if not contact_opps:
                return
        for stage_name, stage_id in stage_map.items():
            if contact_opps is not None:
                opps = [o for o in contact_opps
                        if not stage_id or o.get("pipelineStageId") == stage_id]
                if not opps:
                    continue
            else:
                opps = get_opportunities(location_id, pipeline_id, stage_id if stage_id else None)
            is_target_stage = any(t in stage_name for t in TARGET_STAGES)
            priority = TARGET_STAGES.get(stage_name, "MEDIUM")
            logger.info(f"Poller: {label} stage '{stage_name}' returned {len(opps)} opportunities")

            for opp in opps:
                try:
                    contact_id = opp.get("contact", {}).get("id") or opp.get("contactId") or ""
                    contact_name = opp.get("contact", {}).get("name", "") or opp.get("name", "")
                    if not contact_id:
                        logger.warning(f"Poller: skipping opp with no contact_id: {opp.get('id', '?')}")
                        continue

                    # Existing lead — keep stage AND contact info in sync with
                    # GHL (GHL is the system-of-record). Refreshes name, phone,
                    # email, address, zip + custom fields so edits the client
                    # makes in GHL show up on the dashboard within one poll
                    # cycle.
                    existing = db.query(Lead).filter(Lead.ghl_contact_id == contact_id).first()
                    # ghl_contact_id is UNIQUE, so a contact has exactly one lead
                    # row. If that row belongs to the OTHER twin (A's v2 vs B's
                    # v2b), never touch it — leave it on whichever board claimed
                    # the contact first, so the two passes can't fight over a
                    # contact that sits in both GHL pipelines. (v1/legacy handling
                    # is unchanged.)
                    if existing and existing.pipeline_version in _BOARD_VERSIONS and existing.pipeline_version != cfg.version:
                        continue

                    # A placeholder row the contact mirror made, which this
                    # opportunity now claims. ADOPT it — fall through to the
                    # creation path below, which fills it in properly.
                    #
                    # This has to exist because the mirror reads the contact
                    # LIST and runs every 5 minutes, while this poller reads
                    # opportunity CARDS. A new lead appears as a contact
                    # slightly before GHL's automation creates its card, so
                    # the mirror usually gets there first and the row already
                    # exists by the time the opportunity shows up. Without
                    # this, that row stayed pipeline_version="contact"
                    # forever: off every board, no Estimate, no dashboard-link
                    # note, and no new-lead alert to Alan or Olga. Every lead
                    # that came in on 2026-09-30 landed that way.
                    #
                    # Adopted in place rather than deleted and re-created, so
                    # the texts and calls already pulled against this lead id
                    # (and contacts.lead_id) stay attached.
                    shadow = None
                    if existing is not None and existing.pipeline_version == "contact":
                        shadow = existing
                        existing = None
                    if existing:
                        changed = False
                        stage_changed = bool(stage_id and existing.ghl_pipeline_stage_id != stage_id)

                        # Never let a poll drag a lead BACKWARD across the
                        # estimate-sent line. This is the no-tag send race: we
                        # moved the lead to ESTIMATE SENT and pushed GHL, but
                        # the opp is still showing pre-send here because our
                        # push lagged/failed and (no tag) no GHL workflow moved
                        # it. Reverting would bounce it out of Estimate Sent.
                        # Re-assert our stage to GHL instead. Scoped to the 24h
                        # window after the lead's last local change so genuine
                        # manual GHL moves still win once the send race is over.
                        if stage_changed and _is_backward_across_send(existing.ghl_pipeline_stage_id, stage_id, cfg):
                            recent = False
                            try:
                                upd = datetime.fromisoformat(str(existing.updated_at).replace("Z", "+00:00"))
                                if upd.tzinfo is None:
                                    upd = upd.replace(tzinfo=timezone.utc)
                                recent = (datetime.now(timezone.utc) - upd) <= _SELF_HEAL_WINDOW
                            except Exception:
                                recent = False
                            if recent:
                                logger.warning(
                                    f"Poller: GHL shows lead {existing.id} back in pre-send stage "
                                    f"'{stage_name}' but local is post-send "
                                    f"'{cfg.stage_name_by_id.get(existing.ghl_pipeline_stage_id, existing.ghl_pipeline_stage_id)}'; "
                                    f"re-asserting to GHL instead of reverting (no-tag send race)."
                                )
                                if existing.ghl_opportunity_id:
                                    try:
                                        from services.ghl import update_opportunity_stage
                                        update_opportunity_stage(
                                            existing.ghl_opportunity_id,
                                            existing.ghl_pipeline_stage_id,
                                            existing.ghl_location_id or None,
                                        )
                                    except Exception as e:
                                        logger.warning(f"Poller self-heal stage push failed for {existing.id}: {e}")
                                stage_changed = False  # suppress the revert

                        if stage_changed:
                            existing.ghl_pipeline_stage_id = stage_id
                            changed = True
                            if cfg.version == PIPELINE_VERSION_TOTAL:
                                # Sterling Sales card moved in GHL: the mirror
                                # field follows, sales_stage never does (a drag
                                # is not a payment). Conflicts go to review.
                                try:
                                    from services.sales_stage import observe_ghl_stage
                                    observe_ghl_stage(db, existing, stage_id)
                                except Exception as e:  # noqa: BLE001
                                    logger.warning(f"Poller: GHL stage conflict check failed for {existing.id}: {e}")
                            logger.info(f"Poller: synced stage for lead {existing.id} -> {stage_id} ({stage_name})")
                            # Stage-change hooks — fire both on every
                            # detected stage transition:
                            #   (a) on_stage_entered → starts P06 LTN (or
                            #       any future stage-triggered sequence)
                            #   (b) U02 → pauses runs if entering a
                            #       terminal stage
                            # Commit the stage change first so neither
                            # hook's transaction deadlocks with this one.
                            try:
                                db.commit()
                                from services.followup_engine import on_stage_entered
                                from services.terminal_stage_guard import on_pipeline_stage_changed
                                on_stage_entered(existing.id, stage_id)
                                on_pipeline_stage_changed(existing.id, stage_id)
                            except Exception as e:
                                logger.warning(f"Poller stage-change hooks failed for lead {existing.id}: {e}")

                        # T1.3: Skip the per-opp get_contact() call when the
                        # opportunity hasn't changed since the last successful
                        # sync. The pre-fix code re-fetched the full contact
                        # for every opp in the pipeline every 5 min — 30-50
                        # wasted GHL calls per cycle. Skip when ALL of:
                        #   - stage didn't change this cycle
                        #   - opp's updatedAt is older than our last sync
                        # If we can't determine an opp timestamp, fall back
                        # to the old behavior (fetch every time) so the
                        # tag-trigger fallback below still works.
                        contact = None
                        opp_updated_raw = opp.get("updatedAt") or opp.get("dateUpdated") or opp.get("lastStageChangeAt") or ""
                        last_sync_raw = existing.dashboard_synced_at or ""
                        # Renaming the CUSTOMER edits the CONTACT, which bumps the
                        # contact's timestamp — NOT the opportunity's. So the
                        # updatedAt check below would skip the rename forever. The
                        # opp payload carries an embedded contact snapshot; when its
                        # name no longer matches what we have stored, force a full
                        # re-fetch so the new name (and any other edited fields)
                        # sync. Trim-compared so trailing-space noise isn't churn.
                        embedded_name = (opp.get("contact") or {}).get("name") or ""
                        contact_name_changed = bool(embedded_name.strip()) and \
                            embedded_name.strip() != (existing.contact_name or "").strip()
                        should_skip_contact = False
                        if not stage_changed and not contact_name_changed and opp_updated_raw and last_sync_raw:
                            try:
                                opp_dt = datetime.fromisoformat(str(opp_updated_raw).replace("Z", "+00:00"))
                                sync_dt = datetime.fromisoformat(str(last_sync_raw).replace("Z", "+00:00"))
                                if opp_dt <= sync_dt:
                                    should_skip_contact = True
                            except Exception:
                                should_skip_contact = False

                        if not should_skip_contact:
                            try:
                                contact = get_contact(contact_id, location_id)
                            except Exception:
                                contact = None
                        if contact:
                            name = contact.get("contactName") or contact.get("name") or ""
                            if not name:
                                first = contact.get("firstName") or ""
                                last = contact.get("lastName") or ""
                                name = f"{first} {last}".strip()
                            phone = contact.get("phone") or ""
                            email = clean_email(contact.get("email"))
                            addr1 = contact.get("address1") or ""
                            city = contact.get("city") or ""
                            state = contact.get("state") or ""
                            postal = contact.get("postalCode") or ""
                            full_address = addr1
                            if city and state:
                                full_address = f"{addr1}, {city}, {state} {postal}".strip(", ")

                            if name and name != existing.contact_name:
                                existing.contact_name = name; changed = True
                            if phone and phone != existing.contact_phone:
                                existing.contact_phone = phone; changed = True
                            if email and email != existing.contact_email:
                                existing.contact_email = email; changed = True
                            if full_address and full_address != existing.address:
                                existing.address = full_address; changed = True
                            if postal and postal != existing.zip_code:
                                existing.zip_code = postal; changed = True

                            # Refresh the customer's answers (fence height
                            # and age, repairs, sides…) from GHL. Written back
                            # only when something changed, so updated_at
                            # doesn't churn.
                            try:
                                current_fd = json.loads(existing.form_data or "{}")
                                if not isinstance(current_fd, dict):
                                    current_fd = {}
                            except Exception:
                                current_fd = {}
                            try:
                                fd_changed = merge_answers(current_fd, contact.get("customFields") or [], location_id)
                            except Exception as e:
                                logger.warning(f"Poller: form answers for {existing.id} failed: {e}")
                                fd_changed = False
                            if fd_changed:
                                existing.form_data = json.dumps(current_fd)
                                changed = True

                        # Stamp dashboard_synced_at whenever we successfully
                        # touched this opp this cycle (even if no fields
                        # changed). Without this stamp, the T1.3 skip-check
                        # above can never fire — we'd re-fetch get_contact
                        # forever because last_sync_raw stayed equal to
                        # ghl_created at the original insert.
                        if contact is not None or should_skip_contact:
                            existing.dashboard_synced_at = _now()
                        if changed:
                            existing.updated_at = _now()
                            db.commit()
                            try:
                                from services.event_bus import publish
                                publish("lead_updated", {"lead_id": existing.id})
                            except Exception:
                                pass
                        elif contact is not None or should_skip_contact:
                            # Commit the sync timestamp even when no fields
                            # changed — otherwise the skip-check is permanently
                            # disabled.
                            db.commit()

                        # Tag-trigger fallback for the follow-up engine.
                        # GHL's ContactTagUpdate webhook is preferred, but if
                        # it ever drops/misfires, this catches new tags on
                        # the next 5-min tick. We only fire when no run has
                        # ever existed for this lead+sequence (any status)
                        # so the poller doesn't keep re-starting completed
                        # runs every tick because the tag is still there.
                        try:
                            ghl_tag_set = [t for t in (contact.get("tags") or []) if t] if contact else []
                            if ghl_tag_set:
                                from database import FollowUpSequence, FollowUpRun
                                from services.followup_engine import start_run

                                # Normalize tags: lowercase, collapse
                                # whitespace, underscore→space. Matches the
                                # webhook path so legacy `estimate_sent`
                                # (underscore) maps to `estimate sent` (space).
                                def _norm_tag(t: str) -> str:
                                    return " ".join(str(t or "").strip().lower().replace("_", " ").split())

                                norm_tags = [_norm_tag(t) for t in ghl_tag_set]
                                seqs = (
                                    db.query(FollowUpSequence)
                                    .filter(FollowUpSequence.active.is_(True))
                                    .all()
                                )
                                for seq in seqs:
                                    te = (seq.trigger_event or "").strip().lower()
                                    if not te.startswith("tag_added:"):
                                        continue
                                    seq_tag = _norm_tag(te[len("tag_added:"):])
                                    if seq_tag not in norm_tags:
                                        continue
                                    any_run = (
                                        db.query(FollowUpRun)
                                        .filter(
                                            FollowUpRun.lead_id == existing.id,
                                            FollowUpRun.sequence_id == seq.id,
                                            FollowUpRun.test_mode.is_(False),
                                        )
                                        .first()
                                    )
                                    if any_run:
                                        continue
                                    start_run(existing.id, seq.id, actor=f"trigger:tag_added:{seq_tag}:poller")
                                    logger.info(
                                        f"Poller: auto-started sequence '{seq.name}' for lead {existing.id} "
                                        f"(tag '{seq_tag}' seen)"
                                    )
                        except Exception as e:
                            logger.warning(f"Poller tag-trigger fallback failed (non-fatal): {e}")
                        continue

                    # New opportunity — create the lead regardless of stage
                    # to maintain a true 1:1 mirror with GHL. Notifications
                    # are gated below so backfilled historical leads from
                    # non-intake stages don't spam the team.

                    # Fetch full contact to get custom fields + details
                    contact = get_contact(contact_id, location_id)
                    if not contact:
                        continue

                    name = contact.get("contactName") or contact.get("name") or ""
                    if not name:
                        first = contact.get("firstName") or ""
                        last = contact.get("lastName") or ""
                        name = f"{first} {last}".strip()

                    phone = contact.get("phone") or ""
                    email = contact.get("email") or ""
                    address = contact.get("address1") or ""
                    city = contact.get("city") or ""
                    state = contact.get("state") or ""
                    postal = contact.get("postalCode") or ""

                    full_address = address
                    if city and state:
                        full_address = f"{address}, {city}, {state} {postal}".strip(", ")

                    if not postal and full_address:
                        from services.geocoder import extract_zip
                        postal = extract_zip(full_address)

                    # Resolve custom fields
                    custom_fields = contact.get("customFields") or []
                    form_data = resolve_custom_fields(custom_fields, location_id)

                    # Check for estimate_sent tag
                    ghl_tags = [t.lower().strip() for t in (contact.get("tags") or [])]
                    already_sent = "estimate_sent" in ghl_tags or "estimate sent" in ghl_tags

                    # Use GHL creation date
                    date_added = contact.get("dateAdded") or contact.get("createdAt") or ""
                    if isinstance(date_added, (int, float)):
                        ghl_created = datetime.fromtimestamp(date_added / 1000, tz=timezone.utc).isoformat()
                    elif date_added:
                        ghl_created = str(date_added).replace("Z", "+00:00")
                    else:
                        ghl_created = _now()

                    # Keep the placeholder's id when adopting one, so every
                    # Message / CallRecording / contacts.lead_id already
                    # pointing at it stays pointed at it.
                    lead_id = shadow.id if shadow is not None else str(uuid.uuid4())
                    now = _now()

                    # New-customer pricing (services/new_pricing.py): the
                    # placeholder already decided it when the mirror made it;
                    # otherwise decide it now, before the estimate is priced.
                    from types import SimpleNamespace
                    from services.new_pricing import uplift_for_new_lead
                    if shadow is not None:
                        uplift_pct = float(shadow.price_uplift_pct or 0)
                    else:
                        uplift_pct = uplift_for_new_lead(db.connection(), SimpleNamespace(
                            id=lead_id, phone_key="", contact_phone=phone, contact_email=email,
                            ghl_contact_id=contact_id, ghl_created_at=ghl_created))

                    if cfg.division == "brick":
                        # Brick leads skip the fence auto-estimate — brick pricing
                        # is a separate later phase. They land on New Lead with no
                        # price; VAs work them manually.
                        service_type = "brick_staining"
                        low, high, breakdown, meta = 0, 0, {}, {}
                        est_priority = priority
                        approval_status, approval_reason = "pending", ""
                        kanban_col = "new_lead"
                    else:
                        service_type = "fence_staining"
                        low, high, breakdown, meta = calculate_estimate(
                            "fence_staining", form_data, postal, 1.0 + uplift_pct / 100.0)
                        est_priority = meta.get("priority") or priority
                        approval_status = meta.get("approval_status", "red")
                        approval_reason = meta.get("approval_reason", "")
                        kanban_col = determine_kanban_column(
                            {**form_data, "address": full_address}, approval_status, postal, approval_reason
                        )

                    from services.on_call import added_by_team
                    added_by = added_by_team(contact)
                    fields = dict(
                        added_by=added_by,
                        ghl_contact_id=contact_id,
                        ghl_location_id=location_id,
                        location_label=label,
                        contact_name=name,
                        contact_phone=phone,
                        contact_email=email,
                        address=full_address,
                        zip_code=postal,
                        service_type=service_type,
                        status="archived" if already_sent else ("estimated" if low > 0 else "new"),
                        kanban_column="archived" if already_sent else kanban_col,
                        priority=est_priority,
                        pipeline_version=cfg.version,
                        division=cfg.division,
                        form_data=json.dumps(form_data),
                        ghl_opportunity_id=opp.get("id", ""),
                        ghl_pipeline_stage_id=stage_id or "",
                        ghl_created_at=ghl_created,
                        dashboard_synced_at=now,
                        updated_at=now,
                    )
                    if shadow is not None:
                        # Adopting the mirror's placeholder: same row, now a
                        # real pipeline lead. created_at is left alone so the
                        # board keeps showing when the customer actually came
                        # in, not when the opportunity card caught up.
                        for k, v in fields.items():
                            setattr(shadow, k, v)
                        lead = shadow
                    else:
                        lead = Lead(id=lead_id, created_at=ghl_created, price_uplift_pct=uplift_pct, **fields)
                        db.add(lead)
                    # Sales sprint (WS-BE3): with dashboard_owns_new_leads on,
                    # a real new lead (intake stage, no estimate yet) is owned
                    # by the dashboard from the start. Off = nothing changes.
                    stamped = False
                    if is_target_stage and not already_sent:
                        try:
                            from services.sales_stage import stamp_new_lead
                            stamped = stamp_new_lead(db, lead, actor="poller")
                        except Exception as e:  # noqa: BLE001
                            logger.warning(f"Poller: sales owner stamp failed for {lead_id}: {e}")

                    estimate = Estimate(
                        id=str(uuid.uuid4()),
                        lead_id=lead_id,
                        service_type=service_type,
                        status="pending",
                        inputs=json.dumps({**form_data, **{f"_{k}": v for k, v in meta.items()}}),
                        breakdown=json.dumps(breakdown),
                        estimate_low=low,
                        estimate_high=high,
                        tiers=json.dumps(meta.get("tiers", {})),
                        approval_status=approval_status,
                        approval_reason=approval_reason,
                        created_at=now,
                    )
                    db.add(estimate)
                    db.commit()
                    new_count += 1
                    if stamped:
                        try:
                            from services.sales_stage import after_new_lead_committed
                            after_new_lead_committed(db, lead, actor="poller")
                        except Exception as e:  # noqa: BLE001
                            logger.warning(f"Poller: TOTAL card for {lead_id} failed: {e}")

                    # Pin the dashboard-link note for EVERY created lead, even
                    # ones created past the intake stage (hot / manual / estimate
                    # already sent) that skip the new-lead alert below and so
                    # historically never got a note. Idempotent + best-effort.
                    try:
                        from services.notifications import pin_dashboard_link_note
                        pin_dashboard_link_note(lead_id, contact_id, location_id or None)
                    except Exception as e:
                        logger.warning(f"Poller dashboard-note pin failed for {lead_id}: {e}")

                    if is_target_stage and not already_sent:
                        logger.info(f"Poller: new lead {lead_id} from {label}/{cfg.name}/{stage_name}: {name}")
                        notify_new_lead(lead.to_dict(), board_label=cfg.board_label)
                        try:
                            from services.on_call import start_clock
                            if not added_by:  # a referral typed in by hand: no clock
                                start_clock(lead_id)
                        except Exception as e:  # noqa: BLE001
                            logger.warning(f"Poller: on-call start_clock failed for {lead_id}: {e}")
                        # Start any sequence triggered by lead_created, keyed on
                        # the pipeline's brand (A="sterling"; B="sterling_b",
                        # which has no seeded sequences → no enrollment).
                        try:
                            from services.followup_engine import on_lead_created
                            on_lead_created(lead_id, brand=cfg.brand)
                        except Exception as e:
                            logger.warning(f"Poller on_lead_created hook failed for {lead_id}: {e}")
                        # Fake name + real-name email → fix the name once, in
                        # the background (services/name_from_email.py).
                        try:
                            from services.name_from_email import check_lead_soon
                            check_lead_soon(lead_id)
                        except Exception as e:  # noqa: BLE001
                            logger.warning(f"Poller name check not started for {lead_id}: {e}")
                    else:
                        logger.info(f"Poller: backfilled lead {lead_id} from {label}/{stage_name}: {name} (no notify — non-intake stage)")

                except Exception as e:
                    db.rollback()
                    error_count += 1
                    logger.error(f"Poller: failed to process opp {opp.get('id', '?')}: {e}")

        logger.info(f"Poller: {label} done — {new_count} new, {error_count} errors")

    except Exception as e:
        logger.error(f"Poller sync error for {label}: {e}")
    finally:
        db.close()


# One lead pull at a time: the 5-minute loop and an instant form-fill pull
# (services/fast_sync.py:new_lead_soon) must not both insert the same lead.
_POLL_LOCK = threading.Lock()


def poll_ghl_contacts():
    """Sync leads from both GHL locations with delay between to avoid rate limits."""
    with _POLL_LOCK:
        _poll_ghl_contacts()


def poll_one_contact(contact_id: str) -> None:
    """Pull one person's opportunity from both Sterling pipelines, for a form
    fill we were just told about. Two cheap GHL calls per pipeline."""
    settings = get_settings()
    cfgs = (_CFG_A, _CFG_B) + ((_CFG_TOTAL,) if _total_sync_on() else ())
    with _POLL_LOCK:
        for cfg in cfgs:
            _sync_location(settings.ghl_location_id, settings.ghl_location_1_label, cfg,
                           only_contact=contact_id)


def _poll_ghl_contacts():
    import time
    settings = get_settings()
    _sync_location(settings.ghl_location_id, settings.ghl_location_1_label, _CFG_A)
    # Sterling Leads B — the STERLING pipeline, same Cypress location as A.
    # Sequential pass (paced by the shared GHL rate-limit bucket).
    time.sleep(2)
    _sync_location(settings.ghl_location_id, settings.ghl_location_1_label, _CFG_B)

    # TOTAL — the 5-stage sales board (sales sprint). Off until the dashboard
    # owns leads, so today's GHL call budget is unchanged.
    if _total_sync_on():
        time.sleep(2)
        _sync_location(settings.ghl_location_id, settings.ghl_location_1_label, _CFG_TOTAL)

    # Brick Staining division — off until a brick pipeline name is configured.
    # Stage-agnostic: leads are created for every stage (1:1 GHL mirror) and
    # stamped division="brick", so intake works before we know brick's stages.
    brick_name = (settings.ghl_pipeline_brick_name or "").strip()
    if brick_name:
        cfg_brick = _PipelineCfg(
            name=brick_name.lower(), version="brick", brand="brick",
            board_label="Brick Leads", stage_order={}, estimate_sent_order=9999,
            stage_name_by_id={}, division="brick",
        )
        brick_loc = (settings.ghl_pipeline_brick_location_id or "").strip() or settings.ghl_location_id
        time.sleep(2)
        _sync_location(brick_loc, "Brick", cfg_brick)
    # Woodlands disabled — no longer pulling leads from this location
    # time.sleep(10)
    # _sync_location(settings.ghl_location_id_2, settings.ghl_location_2_label)


def poll_ghl_messages(max_leads: int = 60, sleep_between: float = 0.5) -> dict:
    """Pull text threads for open leads, a rotating slice per run.

    This is the ONLY way texts get in. The GHL message webhook this was
    written as a "safety net" for went silent in April 2026 — the last text
    it delivered is dated 9 July — and this poller shipped switched off,
    picking 10 leads by updated_at when it did run. By September, 1 of 616
    open leads had any stored SMS, and the callback list was ranking blind
    to the channel most customers actually answer on.

    Selection: EVERY lead with a GHL contact id, least-recently-checked
    first, stamped in a `finally` so one lead that always fails can't jam the
    rotation. Whole threads, paginated, so the reader sees the front of a
    conversation and not just its last 20 lines.

    Why every lead (changed 2026-09-29): this used to filter on
    CALL_LIST_STAGE_IDS, whose five stages are all *post*-estimate — ESTIMATE
    SENT and later. So conversations were fetched only for people who already
    had a price, and the group that most needs reading (no estimate yet, still
    deciding whether to reply) was the one group never fetched. The effect
    measured on the day this changed: of 1,972 contacts, 766 had any text
    stored and 668 had a real inbound message. Two thirds of the customer base
    had no readable history, which is also why the AI thread reader had so
    little to work with.

    Cost: ~2 GHL requests per lead. At 60 leads every 5 minutes that is
    ~17,000/day against a 200,000 cap. A full pass over ~2,400 leads takes
    about 3.5 hours, so every lead is refreshed several times a day.
    """
    import time

    db = get_db()
    try:
        leads = (
            db.query(Lead)
            .filter(Lead.ghl_contact_id.isnot(None), Lead.ghl_contact_id != "")
            .filter(Lead.is_test == False)  # noqa: E712
            .order_by(Lead.messages_checked_at.asc())
            .limit(max(1, int(max_leads)))
            .all()
        )

        new_count = 0
        for lead in leads:
            try:
                new_count += _sync_messages_for_lead(db, lead)
                db.commit()
            except Exception as e:
                db.rollback()
                logger.error(f"Message sync failed for lead {lead.id}: {e}")
            finally:
                # Stamped whatever happened above. A lead that raises every
                # time would otherwise keep sorting first and the rotation
                # would re-try it forever, reaching nobody else.
                lead.messages_checked_at = _now()
                try:
                    db.commit()
                except Exception:
                    db.rollback()
            if sleep_between:
                time.sleep(sleep_between)

        if new_count > 0:
            logger.info(f"Message poller: synced {new_count} new messages")
        return {"leads": len(leads), "new_messages": new_count}

    except Exception as e:
        logger.error(f"Message poller error: {e}")
        return {"leads": 0, "new_messages": 0, "error": str(e)}
    finally:
        db.close()


def _sync_messages_for_lead(db, lead) -> int:
    """Fetch this lead's conversations and store every message we don't have.

    Goes through the `ghl` module (not names imported into this one) so a
    test can stub the network at a single seam.
    """
    from services import ghl as ghl_api

    location_id = lead.ghl_location_id or None
    added = 0
    newest_inbound: tuple[str, str] | None = None     # (created_at, body)
    new_inbound: list[tuple[str, str, str]] = []      # (created_at, body, ghl id)
    if ghl_api.loc2_pulls_paused(location_id):
        return 0   # Thomas's Woodlands account: no pulls (2026-11-13)

    for convo in ghl_api.get_conversations(lead.ghl_contact_id, location_id):
        convo_id = convo.get("id", "")
        if not convo_id:
            continue
        msgs = ghl_api.get_conversation_messages_all(convo_id, location_id)
        ids = [m.get("id") for m in msgs if m.get("id")]
        if not ids:
            continue

        # Dedupe against exactly the ids in hand. The webhook may have stored
        # some of these already, and ghl_message_id is unique, so a blind
        # insert would abort the whole lead on the first clash.
        known: set[str] = set()
        for i in range(0, len(ids), 200):
            known.update(
                r[0] for r in db.query(Message.ghl_message_id)
                .filter(Message.ghl_message_id.in_(ids[i:i + 200]))
                .all()
            )

        for m in msgs:
            ghl_id = m.get("id", "")
            if not ghl_id or ghl_id in known:
                continue
            direction = "inbound" if m.get("direction") == "inbound" else "outbound"
            body = m.get("body") or m.get("message") or ""
            created = m.get("dateAdded") or _now()
            attachments = m.get("attachments") or []
            db.add(Message(
                id=str(uuid.uuid4()),
                ghl_contact_id=lead.ghl_contact_id,
                lead_id=lead.id,
                direction=direction,
                body=body,
                message_type=m.get("messageType") or m.get("type") or "SMS",
                ghl_message_id=ghl_id,
                created_at=created,
                attachments_json=json.dumps(attachments),
            ))
            known.add(ghl_id)
            added += 1
            # A photo with no caption is still the customer answering us.
            # Requiring a non-empty body here is what made every MMS look
            # like silence.
            if direction == "inbound" and body.strip():
                new_inbound.append((str(created), body, ghl_id))
            if direction == "inbound" and (body.strip() or attachments):
                if newest_inbound is None or created > newest_inbound[0]:
                    label = body.strip() or f"[sent {len(attachments)} attachment(s)]"
                    newest_inbound = (created, label)

    if newest_inbound:
        created, body = newest_inbound
        lead.customer_responded = True
        lead.customer_response_text = body
        lead.updated_at = _now()
        # Only announce a reply that is actually new. The first pass over a
        # lead backfills months of history, and a "customer replied" toast
        # for a text from March helps nobody.
        if created[:10] >= clock.add_days_iso(clock.today_ct_iso(), -2):
            publish("customer_reply", {
                "lead_id": lead.id,
                "contact_name": lead.contact_name,
                "body": body[:200],
            })
    # Sales sprint (WS-BE3): each newly stored, recent customer text goes
    # through the engine's on_inbound_message (STOP check for every lead; the
    # reply task only for dashboard-owned leads). Same two-day window as the
    # toast above, so a first backfill of months of history doesn't replay.
    if new_inbound:
        since = clock.add_days_iso(clock.today_ct_iso(), -2)
        recent = sorted(m for m in new_inbound if m[0][:10] >= since)
        if recent:
            try:
                db.flush()
                from services.sales_stage import on_inbound
                for _created, text, mid in recent:
                    on_inbound(db, lead, text, message_id=mid)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"on_inbound_message from message sync failed for {lead.id}: {e}")
    return added
