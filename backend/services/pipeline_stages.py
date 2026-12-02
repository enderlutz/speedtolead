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


# ── TOTAL pipeline (sales sprint 2026-12-01, WS-BE3) ─────────────────────
# The one 5-stage sales board. Dashboard-owned leads (lead.sales_owner ==
# 'dashboard') have their 5-stage `sales_stage` mirrored here; A and B keep
# working exactly as before for GHL-owned leads.
#
# !! RE-VERIFY BEFORE ACTIVATION: the CLOSED JOB (-> WON) and LOST (-> CLOSED)
# ids below share a suffix and may have been transcribed wrong. Re-pull them
# from the live API (ghl-sterling connector) before dashboard_owns_new_leads
# is switched on. Either can be corrected without a deploy through
# system_config `total_stage_won_id` / `total_stage_closed_id` (and any stage
# through `total_stage_<sales_stage>_id`).
TOTAL_PIPELINE_ID = "xZWVoIlIrV2Dtaa6FCjM"
TOTAL_PIPELINE_NAME = "total"           # case-insensitive GHL pipeline name
PIPELINE_VERSION_TOTAL = "v3"           # pipeline_version of leads created from TOTAL cards

TOTAL_STAGE_NEW_LEAD = "a7b3a2c4-3f01-427e-b619-2bbe17633245"
TOTAL_STAGE_INFO_NEEDED = "c3bc9eb7-7999-4ec8-a218-10f6642255ae"   # GHL name: ASKING FOR ADDRESS (-> INFO NEEDED)
TOTAL_STAGE_ESTIMATE_SENT = "88411326-b456-4417-b11a-f9abe4363379"
TOTAL_STAGE_TALKING = "e41ffb73-8fd1-49e3-8cd1-b7998a5662e8"       # to be archived (call outcome, not a stage)
TOTAL_STAGE_WON = "f3b60bdd-1390-48f5-8481-13389eb244d5"           # GHL name: CLOSED JOB (-> WON)   RE-VERIFY
TOTAL_STAGE_CLOSED = "fe75ba87-1390-48f5-8481-13389eb244d5"        # GHL name: LOST (-> CLOSED)      RE-VERIFY
TOTAL_STAGE_NURTURE = "0ee55d48-c9cb-4c8f-9350-fa3cc5beac1b"       # to be archived (sequence state, not a stage)

TOTAL_STAGE_IDS_IN_ORDER: list[tuple[str, str]] = [
    (TOTAL_STAGE_NEW_LEAD, "NEW LEAD"),
    (TOTAL_STAGE_INFO_NEEDED, "ASKING FOR ADDRESS"),
    (TOTAL_STAGE_ESTIMATE_SENT, "ESTIMATE SENT"),
    (TOTAL_STAGE_TALKING, "TALKING"),
    (TOTAL_STAGE_WON, "CLOSED JOB"),
    (TOTAL_STAGE_CLOSED, "LOST"),
    (TOTAL_STAGE_NURTURE, "NURTURE"),
]
TOTAL_STAGE_NAME_BY_ID: dict[str, str] = {sid: name for sid, name in TOTAL_STAGE_IDS_IN_ORDER}

SALES_STAGES: tuple[str, ...] = ("new_lead", "info_needed", "estimate_sent", "won", "closed")

# 5-stage value -> TOTAL stage id (defaults; see total_stage_id for overrides).
SALES_STAGE_TO_TOTAL: dict[str, str] = {
    "new_lead": TOTAL_STAGE_NEW_LEAD,
    "info_needed": TOTAL_STAGE_INFO_NEEDED,
    "estimate_sent": TOTAL_STAGE_ESTIMATE_SENT,
    "won": TOTAL_STAGE_WON,
    "closed": TOTAL_STAGE_CLOSED,
}
# TOTAL stage id -> 5-stage value. TALKING and NURTURE fold into
# estimate_sent (they are a call outcome and a sequence state).
TOTAL_TO_SALES_STAGE: dict[str, str] = {
    **{sid: stage for stage, sid in SALES_STAGE_TO_TOTAL.items()},
    TOTAL_STAGE_TALKING: "estimate_sent",
    TOTAL_STAGE_NURTURE: "estimate_sent",
}


def total_stage_id(db, sales_stage: str) -> str:
    """The TOTAL stage id for a 5-stage value. system_config may override any
    of them (`total_stage_<stage>_id`) so a mistyped id is fixed without a
    deploy. Returns "" for an unknown stage."""
    default = SALES_STAGE_TO_TOTAL.get(sales_stage or "", "")
    if not default:
        return ""
    if db is not None:
        try:
            from database import SystemConfig
            override = (SystemConfig.get(db, f"total_stage_{sales_stage}_id", "") or "").strip()
            if override:
                return override
        except Exception:  # noqa: BLE001 - a broken read falls back to the constant
            pass
    return default
