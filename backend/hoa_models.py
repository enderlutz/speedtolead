"""HOA / commercial outbound (brief 2026-12-19). Kept out of database.py and
out of every residential table: an HOA, its management company and the
professional contacts we research are not leads, never go on the kanban,
never get a residential follow-up, and never share a send queue with
Sequence A/B. Imported by api/hoa.py so create_all makes these NEW tables at
startup; nothing here alters an existing table.

Every record starts on research hold: unverified, no consent, not approved
to send. V2 (2026-12-19): contact eligibility (can we email this professional
inbox?) is screened automatically and kept apart from commercial fit (does
the HOA have wood fence work?); unknown fence fit never blocks outreach,
unknown channel eligibility always does. Nothing in this module sends anything; services/hoa_outreach.py
decides what may go, and its switches start off.
"""
from sqlalchemy import Column, Index, Integer, Text, UniqueConstraint

from database import Base


class HoaImportRun(Base):
    """One registry or seed import (or a dry run of one): what came in, when,
    from where, and the counts, so every record can be traced to a run."""
    __tablename__ = "hoa_import_runs"

    id = Column(Text, primary_key=True)
    kind = Column(Text, nullable=False)          # trec_registry | pilot_seed | mgmt_seed | side_research
    dry_run = Column(Integer, default=1)
    source = Column(Text, default="")            # dataset URL / seed file name
    source_date = Column(Text, default="")
    started_at = Column(Text, default="")
    finished_at = Column(Text, default="")
    counts_json = Column(Text, default="{}")
    notes = Column(Text, default="")
    run_by = Column(Text, default="")


class HoaSourceRecord(Base):
    """One TREC management certificate (or a researched pilot row) exactly as
    the source gave it. Never overwritten by later research: a conflict is
    flagged on the association instead."""
    __tablename__ = "hoa_source_records"
    __table_args__ = (
        Index("idx_hoa_src_group", "association_group_id"),
        Index("idx_hoa_src_priority", "priority"),
    )

    id = Column(Text, primary_key=True)          # TREC-<sha256(certificate url)[:16]>
    association_name = Column(Text, default="")  # exact official name
    association_type = Column(Text, default="")  # POA
    county_reported = Column(Text, default="")
    matched_counties_json = Column(Text, default="[]")
    city_reported = Column(Text, default="")
    zip_reported = Column(Text, default="")
    certificate_url = Column(Text, default="")
    association_group_id = Column(Text, default="")   # provisional: name + city
    possible_duplicate_group_size = Column(Integer, default=1)
    geography_status = Column(Text, default="")  # county_match | city_zip_fallback_review
    priority = Column(Text, default="")          # P1_core_city | P2_county_match | P3_geography_review | exclude_commercial_review | existing_client_check
    source_kind = Column(Text, default="")       # trec_registry | pilot_seed
    source_url = Column(Text, default="")
    source_date = Column(Text, default="")
    raw_json = Column(Text, default="{}")
    # Present in the newest registry export? A pilot certificate that a newer
    # filing replaced stays, flagged for review (never silently dropped).
    in_latest_export = Column(Integer, default=0)
    historical_only = Column(Integer, default=0)
    review_flag = Column(Text, default="")
    association_id = Column(Text, default="")
    first_import_run_id = Column(Text, default="")
    last_import_run_id = Column(Text, default="")
    first_seen_at = Column(Text, default="")
    last_seen_at = Column(Text, default="")


class HoaMgmtOrg(Base):
    """A management company (or a branch of one). One active outreach
    conversation per org at a time: `lock_contact_id`."""
    __tablename__ = "hoa_mgmt_orgs"

    id = Column(Text, primary_key=True)
    name_key = Column(Text, unique=True, nullable=False)   # normalized canonical name
    name = Column(Text, default="")
    parent_name = Column(Text, default="")
    branch = Column(Text, default="")
    website = Column(Text, default="")
    vendor_onboarding_url = Column(Text, default="")
    market = Column(Text, default="")
    priority = Column(Text, default="")          # A | B (seed directory priority)
    portfolio_note = Column(Text, default="")
    source_urls_json = Column(Text, default="[]")
    assigned_contact_id = Column(Text, default="")
    lock_contact_id = Column(Text, default="")   # the one contact in an active conversation
    lock_since = Column(Text, default="")
    independent_managers_ok = Column(Integer, default=0)   # Alan approved separate manager outreach
    existing_client = Column(Integer, default=0)
    notes = Column(Text, default="")
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")


class HoaAssociation(Base):
    """The community we would actually do work for. One per provisional
    name+city group from the registry; the grouping is a guess until a
    person confirms it (`dedupe_status`)."""
    __tablename__ = "hoa_associations"
    __table_args__ = (
        Index("idx_hoa_assoc_status", "status", "priority"),
        Index("idx_hoa_assoc_group", "association_group_id"),
    )

    id = Column(Text, primary_key=True)
    association_group_id = Column(Text, default="")
    legal_name = Column(Text, default="")
    display_name = Column(Text, default="")      # neighborhood name for emails, set by a person
    neighborhood = Column(Text, default="")
    county = Column(Text, default="")
    city = Column(Text, default="")
    physical_address = Column(Text, default="")  # unknown until verified (registry city/ZIP may be a manager's mailbox)
    geography_status = Column(Text, default="")
    priority = Column(Text, default="")
    dedupe_status = Column(Text, default="single")   # single | provisional_group | confirmed | split
    possible_duplicate_count = Column(Integer, default=1)
    mgmt_org_id = Column(Text, default="")
    # Research
    qualification_tier = Column(Text, default="")    # raw seed tier, e.g. A_association_wood_confirmed
    tier = Column(Text, default="")                  # A | B | C | hold | "" (not researched)
    wood_fence_fit = Column(Text, default="unknown")
    fence_material = Column(Text, default="unknown")
    fence_ownership = Column(Text, default="unknown")
    fence_condition = Column(Text, default="unknown")
    linear_ft = Column(Integer, nullable=True)       # documented or measured only, never estimated
    linear_ft_source = Column(Text, default="")
    stain_requirements = Column(Text, default="")
    assessment_status = Column(Text, default="not_started")
    current_vendor = Column(Text, default="")
    bid_cycle = Column(Text, default="")
    evidence_json = Column(Text, default="[]")       # [{url, note, source, date}]
    checklist_json = Column(Text, default="{}")      # research checklist ticks
    conflict_flag = Column(Text, default="")         # new research disagrees with the certificate
    commercial_fit = Column(Text, default="unknown")       # unknown | confirmed | no_fit (asked only after they answer)
    contact_eligibility = Column(Text, default="unknown")  # unknown (no contact yet) | eligible | held
    # Pipeline (V2): imported | contact_discovery | eligibility_checked | eligible | held | approved_batch |
    # outreach | responded | commercial_qualification | walkthrough_scheduled | proposal_sent | board_decision |
    # won | lost | nurture. The first six are set by the screening, never by hand.
    status = Column(Text, default="imported")
    marker = Column(Text, default="")                # existing_customer | disqualified_non_wood | vendor_only | do_not_contact | ownership_unknown | material_transition | commercial_review | stain_policy
    hold_reason = Column(Text, default="research_hold")
    existing_client = Column(Integer, default=0)
    assigned_va = Column(Text, default="")
    next_action = Column(Text, default="")
    next_review_at = Column(Text, default="")
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")


class HoaContact(Base):
    """A professional contact (community manager, company rep) or a company
    mailbox. Never a homeowner's private details. Emails are only ever ones a
    source published; nothing here guesses an address."""
    __tablename__ = "hoa_contacts"
    __table_args__ = (Index("idx_hoa_contact_org", "org_id"),)

    id = Column(Text, primary_key=True)
    email_norm = Column(Text, unique=True, nullable=True)   # lower-cased; NULL when none published
    email = Column(Text, default="")
    name = Column(Text, default="")
    first_name = Column(Text, default="")
    last_name = Column(Text, default="")
    role = Column(Text, default="")
    phone = Column(Text, default="")
    org_id = Column(Text, default="")
    mailbox_kind = Column(Text, default="")      # named_person | generic | routing_only
    channel_type = Column(Text, default="")      # business_candidate | routing_role_only | company_directory
    source_type = Column(Text, default="")       # official_website | certificate_ocr_review_required | public_secondary_source_review_required | routing_only | directory
    source_url = Column(Text, default="")
    source_date = Column(Text, default="")
    evidence_json = Column(Text, default="[]")   # every place this address/person was seen
    verification_status = Column(Text, default="unverified")   # unverified | verified | wrong_person | stale
    verified_by = Column(Text, default="")
    verified_at = Column(Text, default="")
    deliverability = Column(Text, default="unverified")        # unverified | ok | risky | invalid
    consent = Column(Text, default="none")                     # none (cold B2B); never assumed
    send_approved = Column(Integer, default=0)
    approved_by = Column(Text, default="")
    approved_at = Column(Text, default="")
    generic_override_reason = Column(Text, default="")
    suppressed = Column(Integer, default=0)
    suppressed_reason = Column(Text, default="")
    residential_overlap = Column(Text, default="")   # matched a residential lead/contact: manual review
    # Automatic screening (V2). Each part recorded on its own.
    syntax_valid = Column(Integer, default=0)
    domain_check = Column(Text, default="unchecked")   # unchecked | mx_ok | no_mx | error
    domain_checked_at = Column(Text, default="")
    source_use = Column(Text, default="")              # official_current | corroborated | verified_by_person | needs_corroboration | directory_needs_role_review | none
    channel_purpose = Column(Text, default="")         # named_professional | manager_role_mailbox | shared_inbox | routing_only
    eligibility = Column(Text, default="unchecked")    # unchecked | eligible | held | excluded
    eligibility_reasons_json = Column(Text, default="[]")
    eligibility_checked_at = Column(Text, default="")
    suggested_campaign = Column(Text, default="")      # A_community_manager | B_mgmt_company
    best_association_id = Column(Text, default="")
    corroborated_url = Column(Text, default="")
    corroborated_by = Column(Text, default="")
    corroborated_at = Column(Text, default="")
    hold_reason = Column(Text, default="research_hold")
    # Phase 2: mailbox-level validation (MX is not this). unknown | valid |
    # catch_all | invalid | personal | role_inappropriate
    mailbox_validation = Column(Text, default="unknown")
    mailbox_validated_at = Column(Text, default="")
    mailbox_validation_source = Column(Text, default="")
    last_outreach_at = Column(Text, default="")
    reply_count = Column(Integer, default=0)
    notes = Column(Text, default="")
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")


class HoaContactLink(Base):
    """Contact ↔ association (and org) with where we saw the link. A manager
    of many HOAs is one contact with many links, so one conversation."""
    __tablename__ = "hoa_contact_links"
    __table_args__ = (UniqueConstraint("contact_id", "association_id", "source_ref", name="uq_hoa_link"),)

    id = Column(Text, primary_key=True)
    contact_id = Column(Text, nullable=False)
    association_id = Column(Text, default="")
    org_id = Column(Text, default="")
    relationship = Column(Text, default="")      # community_manager | company_contact | association_mailbox
    source_ref = Column(Text, default="")        # seed record id / prospect id
    source_url = Column(Text, default="")
    source_date = Column(Text, default="")
    observed_name = Column(Text, default="")     # name as that source gave it (e.g. "(2024 listing)")
    observed_role = Column(Text, default="")
    created_at = Column(Text, default="")


class HoaSuppression(Base):
    """Global: an address here never gets an HOA email again, from any
    campaign. Opt-out, hard bounce, complaint, do-not-contact."""
    __tablename__ = "hoa_suppressions"

    email_norm = Column(Text, primary_key=True)
    reason = Column(Text, nullable=False)
    source = Column(Text, default="")
    created_at = Column(Text, default="")


class HoaEnrollment(Base):
    """A contact in one campaign. Exists only after Alan approved the
    contact by hand. One per contact per campaign, ever (no re-enrollment)."""
    __tablename__ = "hoa_enrollments"
    __table_args__ = (UniqueConstraint("contact_id", "campaign_key", name="uq_hoa_enroll"),)

    id = Column(Text, primary_key=True)
    contact_id = Column(Text, nullable=False)
    org_id = Column(Text, default="")
    association_id = Column(Text, default="")
    campaign_key = Column(Text, nullable=False)  # A_community_manager | B_mgmt_company
    campaign_version = Column(Text, nullable=False)
    status = Column(Text, default="active")      # active | paused | stopped | completed
    stop_reason = Column(Text, default="")
    custom_subject_1 = Column(Text, default="")  # a reviewed personal first email
    custom_body_1 = Column(Text, default="")
    approved_by = Column(Text, default="")
    batch_id = Column(Text, default="")
    enrolled_at = Column(Text, default="")
    stopped_at = Column(Text, default="")


class HoaOutreachEvent(Base):
    """One planned or sent step. The unique key is the idempotency guard: a
    retry can never make a second message for the same contact/step."""
    __tablename__ = "hoa_outreach_events"
    __table_args__ = (
        UniqueConstraint("contact_id", "campaign_key", "campaign_version", "step", name="uq_hoa_event_step"),
        Index("idx_hoa_event_due", "status", "scheduled_for"),
    )

    id = Column(Text, primary_key=True)
    idempotency_key = Column(Text, unique=True, nullable=False)
    enrollment_id = Column(Text, default="")
    contact_id = Column(Text, nullable=False)
    org_id = Column(Text, default="")
    campaign_key = Column(Text, nullable=False)
    campaign_version = Column(Text, nullable=False)
    step = Column(Integer, nullable=False)       # 1, 5, 12, 24 (the day)
    status = Column(Text, default="scheduled")   # scheduled | sending | sent | failed | blocked | cancelled
    scheduled_for = Column(Text, default="")
    subject = Column(Text, default="")
    body = Column(Text, default="")
    provider = Column(Text, default="")
    provider_message_id = Column(Text, default="")
    sent_at = Column(Text, default="")
    delivery_status = Column(Text, default="")   # delivered | bounced_hard | bounced_soft
    # Phase 2: the RFC Message-ID is made and saved BEFORE the provider call;
    # the provider's own id (queue id / event id) is kept apart from it.
    mime_message_id = Column(Text, default="")
    send_outcome = Column(Text, default="")      # accepted | rejected | deferred | uncertain
    provider_response = Column(Text, default="")
    reconciled_at = Column(Text, default="")
    reply_at = Column(Text, default="")
    opt_out_at = Column(Text, default="")
    reason = Column(Text, default="")            # why blocked / cancelled / failed
    attempts = Column(Integer, default=0)
    attempted_at = Column(Text, default="")      # when a send was claimed (counts toward the day's caps)
    attempted_day = Column(Text, default="")     # Houston date of that claim
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")


class HoaInboundEvent(Base):
    """Replies, bounces, opt-outs and complaints, as they came in."""
    __tablename__ = "hoa_inbound_events"

    id = Column(Text, primary_key=True)
    email_norm = Column(Text, default="")
    contact_id = Column(Text, default="")
    kind = Column(Text, nullable=False)          # reply | out_of_office | referral | opt_out | bounce_hard | bounce_soft | complaint | do_not_contact
    sentiment = Column(Text, default="")         # positive | negative | neutral | unknown (replies only)
    detail = Column(Text, default="")
    provider_message_id = Column(Text, default="")
    received_at = Column(Text, default="")
    handled_by = Column(Text, default="")
    handled_at = Column(Text, default="")


class HoaOpportunity(Base):
    """A real commercial opportunity, opened by a person. Values stay empty
    until someone quotes one; nothing here is estimated."""
    __tablename__ = "hoa_opportunities"

    id = Column(Text, primary_key=True)
    association_id = Column(Text, nullable=False)
    decision_maker_contact_id = Column(Text, default="")
    stage = Column(Text, default="responded")
    quoted_value_cents = Column(Integer, nullable=True)
    expected_value_cents = Column(Integer, nullable=True)
    proposal_scope = Column(Text, default="")
    job_scope = Column(Text, default="")
    board_decision_date = Column(Text, default="")
    next_action = Column(Text, default="")
    owner = Column(Text, default="")
    notes = Column(Text, default="")
    links_json = Column(Text, default="[]")      # approved bids / work orders
    won_at = Column(Text, default="")
    lost_reason = Column(Text, default="")
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")


class HoaTask(Base):
    """A person's job: verify research, triage a reply, check geography or a
    duplicate group. `dedupe_key` keeps re-imports from piling up copies."""
    __tablename__ = "hoa_tasks"
    __table_args__ = (Index("idx_hoa_task_open", "status", "due_at"),)

    id = Column(Text, primary_key=True)
    dedupe_key = Column(Text, unique=True, nullable=False)
    kind = Column(Text, nullable=False)          # verify_research | reply_triage | geography_review | duplicate_review | certificate_conflict | verify_contact
    association_id = Column(Text, default="")
    contact_id = Column(Text, default="")
    org_id = Column(Text, default="")
    title = Column(Text, default="")
    due_at = Column(Text, default="")
    assigned_to = Column(Text, default="")
    status = Column(Text, default="open")        # open | done | dismissed
    note = Column(Text, default="")
    created_at = Column(Text, default="")
    done_at = Column(Text, default="")


class HoaDraft(Base):
    """A hand-written first email waiting for review. Never sent from here:
    approving it copies it onto an enrollment's step 1."""
    __tablename__ = "hoa_drafts"

    id = Column(Text, primary_key=True)
    contact_id = Column(Text, default="")
    association_id = Column(Text, default="")
    subject = Column(Text, default="")
    body = Column(Text, default="")
    notes = Column(Text, default="")
    evidence_json = Column(Text, default="[]")
    status = Column(Text, default="draft_do_not_send")
    created_at = Column(Text, default="")


class HoaSideResearch(Base):
    """Research that is not HOA outreach (e.g. a MUD board's historical
    estimate). Never enrolled, never mixed into HOA campaigns."""
    __tablename__ = "hoa_side_research"

    id = Column(Text, primary_key=True)
    kind = Column(Text, default="")              # mud_district
    name = Column(Text, default="")
    note = Column(Text, default="")
    historical_amount_cents = Column(Integer, nullable=True)
    source_urls_json = Column(Text, default="[]")
    status = Column(Text, default="research_only")
    created_at = Column(Text, default="")


class HoaBatch(Base):
    """An audience Alan approves as a whole. The first is the pilot: 10-15
    contacts he reviews one by one. Later batches are filled automatically
    from eligible contacts, but each still needs his explicit approval."""
    __tablename__ = "hoa_batches"

    id = Column(Text, primary_key=True)
    kind = Column(Text, nullable=False)          # pilot | expansion
    status = Column(Text, default="draft")       # draft | approved | enrolled | cancelled
    size_limit = Column(Integer, default=15)
    created_by = Column(Text, default="")
    approved_by = Column(Text, default="")
    approved_at = Column(Text, default="")
    enrolled_at = Column(Text, default="")
    notes = Column(Text, default="")
    created_at = Column(Text, default="")


class HoaBatchMember(Base):
    __tablename__ = "hoa_batch_members"
    __table_args__ = (UniqueConstraint("batch_id", "contact_id", name="uq_hoa_batch_member"),)

    id = Column(Text, primary_key=True)
    batch_id = Column(Text, nullable=False)
    contact_id = Column(Text, nullable=False)
    association_id = Column(Text, default="")
    campaign_key = Column(Text, default="")
    review_status = Column(Text, default="pending")   # pending | ok | rejected (pilot: Alan, one by one)
    reviewed_by = Column(Text, default="")
    reviewed_at = Column(Text, default="")
    review_note = Column(Text, default="")
    custom_subject_1 = Column(Text, default="")       # a reviewed personal first email (e.g. a draft)
    custom_body_1 = Column(Text, default="")
    created_at = Column(Text, default="")


class HoaDiscoveryEvidence(Base):
    """Where a professional contact was found: an allowed source, its date,
    what it matched and why that inbox may receive a vendor inquiry."""
    __tablename__ = "hoa_discovery_evidence"

    id = Column(Text, primary_key=True)
    contact_id = Column(Text, default="")
    association_id = Column(Text, default="")
    org_id = Column(Text, default="")
    source_url = Column(Text, nullable=False)
    source_kind = Column(Text, nullable=False)   # official_association_site | management_company_community_page | published_business_contact_page | vendor_inquiry_channel
    retrieved_at = Column(Text, nullable=False)
    match_note = Column(Text, default="")        # how it ties to the community / company
    role = Column(Text, default="")
    channel_purpose = Column(Text, default="")
    inquiry_evidence = Column(Text, default="")  # why this channel may receive a vendor inquiry
    adapter = Column(Text, default="manual")
    created_by = Column(Text, default="")
    created_at = Column(Text, default="")


class HoaAuditLog(Base):
    """Every approval, switch, batch, pause, screening run and send attempt."""
    __tablename__ = "hoa_audit_log"
    __table_args__ = (Index("idx_hoa_audit_at", "at"),)

    id = Column(Text, primary_key=True)
    at = Column(Text, nullable=False)
    actor = Column(Text, default="")
    action = Column(Text, nullable=False)
    target = Column(Text, default="")
    detail_json = Column(Text, default="{}")


class HoaDailySnapshot(Base):
    """The day's numbers, kept so the trail survives later edits."""
    __tablename__ = "hoa_daily_snapshots"

    day = Column(Text, primary_key=True)         # Houston date
    metrics_json = Column(Text, default="{}")
    updated_at = Column(Text, default="")


# ── Phase 2 (2026-12-21): client matching, sender safety, discovery ──────

class HoaClientMapping(Base):
    """An explicit, reviewed link between a registry association group and
    a real customer relationship. Replaces name/keyword guessing: a group is
    a client only when a person confirms it with evidence. A plausible match
    is HELD (status possible) until reviewed; nothing is merged and a
    look-alike name is never assumed to be the same association."""
    __tablename__ = "hoa_client_mappings"
    __table_args__ = (Index("idx_hoa_client_group", "association_group_id"),)

    id = Column(Text, primary_key=True)
    association_group_id = Column(Text, nullable=False)   # stable registry group (name + city hash)
    association_id = Column(Text, default="")
    status = Column(Text, default="possible")     # possible | confirmed_client | related_entity_held | not_client
    relation = Column(Text, default="")           # current_project | past_customer | related_entity | look_alike
    matched_by = Column(Text, default="")         # watch_term | legacy_keyword | manual
    match_term = Column(Text, default="")
    reason = Column(Text, default="")
    ambiguity = Column(Text, default="")
    lead_id = Column(Text, default="")            # durable link to the residential/commercial project record
    opportunity_id = Column(Text, default="")     # or an HOA opportunity
    evidence = Column(Text, default="")
    reviewed_by = Column(Text, default="")
    reviewed_at = Column(Text, default="")
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")


class HoaRecipientToken(Base):
    """Opaque per-recipient reference for the unsubscribe link. The link
    carries `ref.signature` only: no email, no name, no ids that mean
    anything outside this table."""
    __tablename__ = "hoa_recipient_tokens"

    ref = Column(Text, primary_key=True)
    contact_id = Column(Text, nullable=False, unique=True)
    created_at = Column(Text, default="")
    used_at = Column(Text, default="")


class HoaProviderEvent(Base):
    """One authenticated provider webhook event, kept once (dedupe by id)."""
    __tablename__ = "hoa_provider_events"

    id = Column(Text, primary_key=True)           # provider event id
    provider = Column(Text, default="")
    kind = Column(Text, default="")               # delivered | bounced | complained | unsubscribed | other
    detail_kind = Column(Text, default="")        # hard | soft | block | expired
    message_id = Column(Text, default="")
    outreach_event_id = Column(Text, default="")
    occurred_at = Column(Text, default="")
    received_at = Column(Text, default="")
    result = Column(Text, default="")             # applied | unmatched | ignored_older | duplicate


class HoaInboundMessage(Base):
    """One message read from the dedicated HOA reply mailbox. Bodies of
    unmatched mail are not kept."""
    __tablename__ = "hoa_inbound_messages"

    id = Column(Text, primary_key=True)           # mailbox message id (Message-ID header or source id)
    source = Column(Text, default="")
    received_at = Column(Text, default="")
    from_norm = Column(Text, default="")
    matched_contact_id = Column(Text, default="")
    matched_event_id = Column(Text, default="")
    match = Column(Text, default="")              # thread | sender | ambiguous | unmatched
    classified_as = Column(Text, default="")      # reply | out_of_office | opt_out | unmatched
    snippet = Column(Text, default="")            # matched replies only, trimmed
    processed_at = Column(Text, default="")


class HoaWorkerState(Base):
    """Cross-process leases, mailbox cursors and health stamps."""
    __tablename__ = "hoa_worker_state"

    name = Column(Text, primary_key=True)
    value = Column(Text, default="")
    holder = Column(Text, default="")
    expires_at = Column(Text, default="")
    updated_at = Column(Text, default="")


class HoaDailyCap(Base):
    """Per Houston day: sends reserved. Reserved with one conditional
    UPDATE so two workers can never pass a cap together."""
    __tablename__ = "hoa_daily_caps"

    day = Column(Text, primary_key=True)
    first_reserved = Column(Integer, default=0)
    total_reserved = Column(Integer, default=0)
    updated_at = Column(Text, default="")


class HoaDiscoverySource(Base):
    """An owner-approved discovery source. Disabled until approved with
    terms/robots evidence; an adapter may read only URLs under `url_prefix`."""
    __tablename__ = "hoa_discovery_sources"

    id = Column(Text, primary_key=True)
    name = Column(Text, default="")
    adapter = Column(Text, default="")            # mgmt_company_site | association_site
    host = Column(Text, nullable=False)
    url_prefix = Column(Text, nullable=False)
    start_urls_json = Column(Text, default="[]")
    org_id = Column(Text, default="")
    association_id = Column(Text, default="")
    purpose = Column(Text, default="")
    terms_url = Column(Text, default="")
    terms_evidence = Column(Text, default="")
    robots_checked_at = Column(Text, default="")
    constraints = Column(Text, default="")
    status = Column(Text, default="proposed")     # proposed | approved | denied | disabled
    approved_by = Column(Text, default="")
    approved_at = Column(Text, default="")
    check_date = Column(Text, default="")
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")


class HoaDiscoveryJob(Base):
    """One page to read for one approved source (the discovery queue)."""
    __tablename__ = "hoa_discovery_jobs"
    __table_args__ = (Index("idx_hoa_disc_job", "status", "next_attempt_at"),
                      UniqueConstraint("source_id", "url", name="uq_hoa_disc_job"))

    id = Column(Text, primary_key=True)
    source_id = Column(Text, nullable=False)
    url = Column(Text, nullable=False)
    status = Column(Text, default="queued")       # queued | done | held | failed
    attempts = Column(Integer, default=0)
    next_attempt_at = Column(Text, default="")
    last_error = Column(Text, default="")
    hold_reason = Column(Text, default="")
    result_json = Column(Text, default="{}")
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")


class HoaFetchCache(Base):
    """What a discovery fetch returned, so the same page is not re-read."""
    __tablename__ = "hoa_fetch_cache"

    url = Column(Text, primary_key=True)
    status = Column(Integer, default=0)
    fetched_at = Column(Text, default="")
    body = Column(Text, default="")               # page text, capped


# ── Sourcing pipeline (2026-12-25 handoff): review, verification ledger ──

class HoaQualificationReview(Base):
    """A reviewer's decision that a published channel is (or is not) right for
    a vendor introduction. Kept apart from mailbox status: a valid mailbox
    never implies this, and this never implies a valid mailbox. Newest row wins."""
    __tablename__ = "hoa_qualification_reviews"
    __table_args__ = (Index("idx_hoa_qreview_contact", "contact_id", "at"),)

    id = Column(Text, primary_key=True)
    contact_id = Column(Text, nullable=False)
    decision = Column(Text, nullable=False)        # approve | reject | defer
    reason = Column(Text, default="")
    source_url = Column(Text, default="")          # evidence the reviewer looked at
    source_checked_at = Column(Text, default="")
    by = Column(Text, default="")
    at = Column(Text, nullable=False)


class HoaVerifyJob(Base):
    """One authorized mailbox-verification batch (the operation ledger).
    Created with a fixed member list; submitted at most once; results applied
    at most once. Never resubmitted after an uncertain submission."""
    __tablename__ = "hoa_verify_jobs"
    __table_args__ = (UniqueConstraint("idem_key", name="uq_hoa_verify_idem"),)

    id = Column(Text, primary_key=True)
    idem_key = Column(Text, nullable=False)        # sha256 of the sorted addresses
    status = Column(Text, default="authorized")    # authorized | submitting | submitted | uncertain | completed | applied | failed | cancelled
    method = Column(Text, default="")              # api | dashboard_csv
    provider = Column(Text, default="bulko")
    provider_job_id = Column(Text, default="")
    member_count = Column(Integer, default=0)
    credit_cap = Column(Integer, default=0)
    credits_charged = Column(Integer, default=0)   # every submitted address counts (refunds noted, never subtracted)
    credits_refunded = Column(Integer, default=0)
    authorized_by = Column(Text, default="")
    authorized_at = Column(Text, default="")
    submitted_by = Column(Text, default="")
    submitted_at = Column(Text, default="")
    applied_by = Column(Text, default="")
    applied_at = Column(Text, default="")
    result_counts_json = Column(Text, default="{}")
    last_error = Column(Text, default="")
    note = Column(Text, default="")
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")


class HoaVerifyMember(Base):
    """One address in one verification job, with the provider's raw answer."""
    __tablename__ = "hoa_verify_members"
    __table_args__ = (UniqueConstraint("job_id", "email_norm", name="uq_hoa_verify_member"),
                      Index("idx_hoa_verify_member_contact", "contact_id"))

    id = Column(Text, primary_key=True)
    job_id = Column(Text, nullable=False)
    contact_id = Column(Text, nullable=False)
    email_norm = Column(Text, nullable=False)
    provider_status = Column(Text, default="")     # valid | invalid | accept_all | unknown | <unsupported>
    provider_reason = Column(Text, default="")
    provider_flags = Column(Text, default="")
    mapped_state = Column(Text, default="")        # what we recorded on the contact
    applied = Column(Integer, default=0)
