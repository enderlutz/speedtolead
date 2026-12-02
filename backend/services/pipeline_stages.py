"""
GHL pipeline stage constants — mirror of frontend V2_STAGES.

The dashboard's stage list is hardcoded for kanban layout stability. This
file is the backend's source of truth for which GHL stage IDs we know
about. When Alan adds new stages in GHL:

  1. Run `GET /api/admin/ghl-stage-diff` (admin-only). It compares the
     live GHL stages against this file and lists what's missing.
  2. Add the missing entries to V2_STAGE_IDS_IN_ORDER below (and to the
     same list in frontend/src/pages/LeadsV2.tsx, in matching order).
  3. If a new stage belongs in CALL_LIST_STAGE_IDS or any other named
     subset, add it there too.

Why a hand-maintained constant instead of dynamic sync: stage IDs are
referenced as named constants across the codebase (V2_ESTIMATE_SENT_STAGE_ID,
CLOSED_SCHEDULED_STAGE_ID, etc.). A dynamic table would require touching
every import site. Additive-only stage changes don't justify the refactor.
"""
from __future__ import annotations

# Full ordered list — mirrors V2_STAGES in frontend/src/pages/LeadsV2.tsx.
# Tuple shape: (stage_id, human-readable name as it appears in GHL).
V2_STAGE_IDS_IN_ORDER: list[tuple[str, str]] = [
    ("e77fa568-8dd1-4f66-83c3-fa70dbd4d570", "New Lead"),
    ("616087fa-4144-454e-b3d3-ff3669cb9461", "HOT LEAD_SEND ESTIMATE"),
    ("86fd0197-38ee-4999-bd26-4cf175aeba6b", "Address Follow Up"),
    ("92585169-bbc1-42c5-945d-63caf780e0b1", "Responded to Address Follow Up"),
    ("dc3600f2-009b-4075-95fa-786823131416", "ESTIMATE SENT"),
    ("3ed8e7e3-6852-469c-bb72-effc1b6df76c", "ESTIMATE_FOLLOW UP LATER"),
    ("8e1eb2cd-b9db-4eb7-aacf-901945cfca9b", "RESPONDED TO ESTIMATE"),
    ("147bd53b-3848-449d-b7c2-7a2cfad2a5f5", "Top Priority-Responded to Estimate"),
    ("f207a600-81c9-4150-941c-e977ea876929", "DECLINED ESTIMATE"),
    ("bbebbdac-0011-4253-9ed7-65522bafde02", "DEAL CLOSED & NOT SCHEDULED"),
    ("3eed5964-573f-445e-a181-1ee28068f066", "CLOSED & SCHEDULED"),
    ("c77b052f-845c-47e9-bba2-4cdba35a94d0", "COMPLETED JOB-HAPPY CUSTOMER- SEND REVIEW"),
    ("5f2cea8e-1f10-411b-b5fd-fa7ffa40cdcc", "COMPLETED JOB- UNHAPPY CUSTOMER"),
    ("d836628c-3094-4a63-b95a-8a5358d251d0", "LONG TERM NURTURE"),
    ("8e17bd4c-5181-40b9-ba1e-bbe9b0547c01", "Responded to long term nurture"),
    ("0ca2e2a6-2990-4a5b-8ace-608393e39b5a", "Cold Leads (Never answered)"),
]

# Fast lookup sets derived from the ordered list above.
KNOWN_STAGE_IDS: set[str] = {sid for sid, _ in V2_STAGE_IDS_IN_ORDER}
STAGE_NAME_BY_ID: dict[str, str] = {sid: name for sid, name in V2_STAGE_IDS_IN_ORDER}

# Stages where the Call List panel surfaces leads for the sales-call
# campaign. Range: ESTIMATE SENT through DEAL CLOSED & NOT SCHEDULED.
# Explicitly EXCLUDES:
#   - DECLINED ESTIMATE (per user — dead leads don't belong in a call queue)
#   - CLOSED & SCHEDULED and downstream (already won — no callback needed)
# The dedicated "Call N Pre/Post Estimate" stages were deleted in GHL (2026-07).
CALL_LIST_STAGE_IDS: set[str] = {
    "dc3600f2-009b-4075-95fa-786823131416",  # ESTIMATE SENT
    "3ed8e7e3-6852-469c-bb72-effc1b6df76c",  # ESTIMATE_FOLLOW UP LATER
    "8e1eb2cd-b9db-4eb7-aacf-901945cfca9b",  # RESPONDED TO ESTIMATE
    "147bd53b-3848-449d-b7c2-7a2cfad2a5f5",  # Top Priority-Responded to Estimate
    "bbebbdac-0011-4253-9ed7-65522bafde02",  # DEAL CLOSED & NOT SCHEDULED
}

# Stages eligible for the one-time opportunity_value backfill. Broader
# than CALL_LIST_STAGE_IDS because the backfill is about historical
# data (leads that have ever had an estimate), not about active calling.
# Includes terminal-ish stages (DECLINED, LONG TERM NURTURE, Cold Leads)
# because GHL still benefits from knowing what the deal would have been
# worth even if it's dormant.
# EXCLUDES (per user) — these are explicitly NOT in scope:
#   - CLOSED & SCHEDULED (post-sale, manual value likely set already)
#   - COMPLETED JOB-HAPPY CUSTOMER
#   - COMPLETED JOB- UNHAPPY CUSTOMER
#   - Everything BEFORE ESTIMATE SENT (no estimate yet → no signature price)
OPP_VALUE_BACKFILL_STAGE_IDS: set[str] = {
    "dc3600f2-009b-4075-95fa-786823131416",  # ESTIMATE SENT
    "3ed8e7e3-6852-469c-bb72-effc1b6df76c",  # ESTIMATE_FOLLOW UP LATER
    "8e1eb2cd-b9db-4eb7-aacf-901945cfca9b",  # RESPONDED TO ESTIMATE  ← user said "most important"
    "147bd53b-3848-449d-b7c2-7a2cfad2a5f5",  # Top Priority-Responded to Estimate
    "f207a600-81c9-4150-941c-e977ea876929",  # DECLINED ESTIMATE
    "bbebbdac-0011-4253-9ed7-65522bafde02",  # DEAL CLOSED & NOT SCHEDULED
    "d836628c-3094-4a63-b95a-8a5358d251d0",  # LONG TERM NURTURE
    "8e17bd4c-5181-40b9-ba1e-bbe9b0547c01",  # Responded to long term nurture
    "0ca2e2a6-2990-4a5b-8ace-608393e39b5a",  # Cold Leads (Never answered)
}


# ── Sterling Sales pipeline (Phase 2B, 2026-12-02) ───────────────────────
# The one six-stage sales board in GHL, created 2026-12-02 in the Sterling
# location (SuEQHXcGVGUP00p6r6ME) and verified by API the same day. It
# replaces TOTAL (xZWVoIlIrV2Dtaa6FCjM), which the GHL API no longer returns.
# The old TOTAL stage ids (including the mistyped CLOSED JOB / LOST pair) are
# gone from this file on purpose: nothing may push to them.
#
# Every id can be corrected without a deploy through system_config:
#   sales_pipeline_id               the pipeline
#   sales_stage_<sales_stage>_id    a stage (legacy key total_stage_<stage>_id
#                                   is still read, the new key wins)
SALES_PIPELINE_ID = "0TusziYXOJvVLQnoSfGv"
SALES_PIPELINE_NAME = "sterling sales"   # informational; the poller matches by id
PIPELINE_VERSION_TOTAL = "v3"           # pipeline_version of leads created from Sterling Sales cards

SALES_STAGE_NEW_LEAD = "537b1eb6-55d8-4bda-a815-f8c69c9c74e2"
SALES_STAGE_INFO_NEEDED = "0521e7bd-6aba-4378-ab46-06c667929705"
SALES_STAGE_ESTIMATE_PRESENTED = "16d1313d-26f7-4a33-b458-4888c29621b7"
SALES_STAGE_CLOSED_WON = "48024c33-5cb8-429b-bc9c-d860fec1510a"
SALES_STAGE_CLOSED_LOST = "ce4257ca-2f24-4b82-833e-c054dcdf2b01"
SALES_STAGE_CAMPAIGN_COMPLETED = "39132e89-cfa3-4555-b0cf-0a33590d780f"

SALES_STAGE_IDS_IN_ORDER: list[tuple[str, str]] = [
    (SALES_STAGE_NEW_LEAD, "New Lead"),
    (SALES_STAGE_INFO_NEEDED, "Information Needed"),
    (SALES_STAGE_ESTIMATE_PRESENTED, "Estimate Presented"),
    (SALES_STAGE_CLOSED_WON, "Closed Won"),
    (SALES_STAGE_CLOSED_LOST, "Closed Lost"),
    (SALES_STAGE_CAMPAIGN_COMPLETED, "Campaign Completed"),
]
SALES_STAGE_NAME_BY_ID: dict[str, str] = {sid: name for sid, name in SALES_STAGE_IDS_IN_ORDER}

# Stored sales_stage values. 'estimate_sent' and 'closed' are kept as the
# stored keys (every row, test and screen already uses them); the brief's
# names are aliases: estimate_presented == estimate_sent, closed_lost == closed.
SALES_STAGES: tuple[str, ...] = ("new_lead", "info_needed", "estimate_sent", "won", "closed",
                                 "campaign_completed")
STAGE_ALIASES: dict[str, str] = {
    "estimate_presented": "estimate_sent",
    "closed_lost": "closed",
    "lost": "closed",
    "closed_won": "won",
}
PUBLIC_STAGE_NAME: dict[str, str] = {
    "new_lead": "new_lead", "info_needed": "info_needed", "estimate_sent": "estimate_presented",
    "won": "won", "closed": "closed_lost", "campaign_completed": "campaign_completed",
}

# sales_stage -> Sterling Sales stage id (defaults; see sales_stage_id()).
SALES_STAGE_TO_GHL: dict[str, str] = {
    "new_lead": SALES_STAGE_NEW_LEAD,
    "info_needed": SALES_STAGE_INFO_NEEDED,
    "estimate_sent": SALES_STAGE_ESTIMATE_PRESENTED,
    "won": SALES_STAGE_CLOSED_WON,
    "closed": SALES_STAGE_CLOSED_LOST,
    "campaign_completed": SALES_STAGE_CAMPAIGN_COMPLETED,
}
GHL_TO_SALES_STAGE: dict[str, str] = {sid: stage for stage, sid in SALES_STAGE_TO_GHL.items()}

# GHL native opportunity status per stage. Stage and status are independent
# GHL fields and both are written. 'abandoned' for Campaign Completed is
# UNVERIFIED: confirm GHL's abandoned semantics by API before any live write.
SALES_STAGE_TO_GHL_STATUS: dict[str, str] = {
    "new_lead": "open", "info_needed": "open", "estimate_sent": "open",
    "won": "won", "closed": "lost", "campaign_completed": "abandoned",
}
ABANDONED_STATUS_VERIFIED = False

# ── Backward-compatible names (TOTAL, sprint 2026-12-01) ─────────────────
# Existing imports keep working, now pointing at Sterling Sales. The TALKING
# and NURTURE stages no longer exist; TOTAL_STAGE_WON is the verified Closed
# Won id (the old, possibly mistyped f3b60bdd-... value is gone).
TOTAL_PIPELINE_ID = SALES_PIPELINE_ID
TOTAL_PIPELINE_NAME = SALES_PIPELINE_NAME
TOTAL_STAGE_NEW_LEAD = SALES_STAGE_NEW_LEAD
TOTAL_STAGE_INFO_NEEDED = SALES_STAGE_INFO_NEEDED
TOTAL_STAGE_ESTIMATE_SENT = SALES_STAGE_ESTIMATE_PRESENTED
TOTAL_STAGE_WON = SALES_STAGE_CLOSED_WON
TOTAL_STAGE_CLOSED = SALES_STAGE_CLOSED_LOST
TOTAL_STAGE_IDS_IN_ORDER = SALES_STAGE_IDS_IN_ORDER
TOTAL_STAGE_NAME_BY_ID = SALES_STAGE_NAME_BY_ID
SALES_STAGE_TO_TOTAL = SALES_STAGE_TO_GHL
TOTAL_TO_SALES_STAGE = GHL_TO_SALES_STAGE


def normalize_stage(stage: str) -> str:
    """A stage name in any accepted spelling -> the stored key ('' if unknown)."""
    s = (stage or "").strip().lower()
    s = STAGE_ALIASES.get(s, s)
    return s if s in SALES_STAGES else ""


def _cfg(db, key: str) -> str:
    if db is None:
        return ""
    try:
        from database import SystemConfig
        return (SystemConfig.get(db, key, "") or "").strip()
    except Exception:  # noqa: BLE001 - a broken read falls back to the constant
        return ""


def sales_pipeline_id(db=None) -> str:
    return _cfg(db, "sales_pipeline_id") or SALES_PIPELINE_ID


def sales_stage_id(db, sales_stage: str) -> str:
    """The Sterling Sales stage id for a stored stage (aliases accepted).
    system_config `sales_stage_<stage>_id` (or the legacy
    `total_stage_<stage>_id`) overrides it. "" for an unknown stage."""
    stage = normalize_stage(sales_stage)
    default = SALES_STAGE_TO_GHL.get(stage, "")
    if not default:
        return ""
    return _cfg(db, f"sales_stage_{stage}_id") or _cfg(db, f"total_stage_{stage}_id") or default


def ghl_status_for(sales_stage: str) -> str:
    return SALES_STAGE_TO_GHL_STATUS.get(normalize_stage(sales_stage), "open")


def total_stage_id(db, sales_stage: str) -> str:
    """Backward-compatible name for sales_stage_id()."""
    return sales_stage_id(db, sales_stage)
