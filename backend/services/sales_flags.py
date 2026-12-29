"""Sales-sprint switches (2026-12-01). Every new sales behaviour ships off
and is turned on from system_config without a deploy, one at a time:

  closer_routing_on         new leads go to an Available closer (Alan/Amy) with a claim lock
  dashboard_owns_new_leads  new estimates are followed up by the dashboard, never GHL tags
  followup_shadow           the engine logs what it would send and sends nothing
  historical_recovery_on    recovery cohorts may be enrolled
  meta_capi_on              Meta Conversions API events are sent
  sales_outbox_sender_on    the sales outbox sender may run at all (Phase 2B, 2026-12-02)
  ghl_opportunity_sync_on   the sender may push Sterling Sales stage/status/value to GHL

Phase 2D (2026-12-02), all off:
  channel_prefs_on          staff may record text-only / email-only / no-calls / STOP
                            preferences, and PERSON-sent texts/emails honour them too
                            (automated sends always honour recorded restrictions)
  estimate_versions_on      every estimate save / edit / send stores a version snapshot
  estimate_quality_block_on the pre-send quality warnings block Approve & Send until
                            acknowledged (off = warnings are shown only)
  estimate_corrections_on   staff can open an "estimate_correction" task
  final_payment_won_on      a verified FINAL invoice payment with no sale yet marks Won
  call_consolidation_on     a human call task and an automated touch (or two call
                            tasks) within call_consolidation_days merge into one task
  estimate_send_sales_board_on  (2026-12-10) Send = dashboard owns the lead, GHL card to
                            Sterling Sales / Estimate Presented, Sequence B starts at
                            delivery unless the lead page's follow-ups switch is off
  dashboard_first_text_on  (2026-12-10) a form lead's first text + Sterling Sales /
                            New Lead card come from the dashboard; GHL only pings
  project_examples_on       {{project_example}} resolves to an approved example
                            (off = any step using it is skipped, never sent raw)
  project_examples_price_band_on  examples may include their price band

`followup_master_on` (existing) stays the master kill switch for all
automated sends.
"""
from __future__ import annotations

CLOSER_ROUTING = "closer_routing_on"
DASHBOARD_OWNS_NEW_LEADS = "dashboard_owns_new_leads"
FOLLOWUP_SHADOW = "followup_shadow"
HISTORICAL_RECOVERY = "historical_recovery_on"
META_CAPI = "meta_capi_on"
FOLLOWUP_MASTER = "followup_master_on"
# Phase 2B (2026-12-02). Both must be on before a single GHL opportunity
# write leaves the outbox; Meta also needs META_CAPI (and has no sender yet).
SALES_OUTBOX_SENDER = "sales_outbox_sender_on"
GHL_OPPORTUNITY_SYNC = "ghl_opportunity_sync_on"
# Phase 2D (2026-12-02)
CHANNEL_PREFS = "channel_prefs_on"
ESTIMATE_VERSIONS = "estimate_versions_on"
ESTIMATE_QUALITY_BLOCK = "estimate_quality_block_on"
ESTIMATE_CORRECTIONS = "estimate_corrections_on"
FINAL_PAYMENT_WON = "final_payment_won_on"
CALL_CONSOLIDATION = "call_consolidation_on"
PROJECT_EXAMPLES = "project_examples_on"
PROJECT_EXAMPLES_PRICE_BAND = "project_examples_price_band_on"
# 2026-12-10 (Alan): "Send" on a lead page hands the lead to the dashboard.
# The GHL card goes straight to Sterling Sales -> Estimate Presented (moved
# there, or made there for a call-in), never A's old ESTIMATE SENT, and the
# old "estimate sent" tag is never added. With the follow-ups switch on the
# lead page, Sequence B starts the moment the estimate is delivered; off, it
# never starts. Off (default) = today's send, unchanged.
ESTIMATE_SEND_SALES_BOARD = "estimate_send_sales_board_on"
# 2026-12-10 (Alan): the dashboard, not GHL, sends a form lead's first text
# and makes its Sterling Sales / New Lead card (services/first_text.py).
# GHL only pings /webhook/ghl/form-fill. Off = the ping is ignored.
DASHBOARD_FIRST_TEXT = "dashboard_first_text_on"
# 2026-12-13 (Alan): a final no (hired someone else, doing it themselves, a
# clear no, asked us to stop), a number that can't take texts, or a marked
# duplicate moves the customer to Closed lost on its own and stops the
# follow-ups (services/auto_lost.py). Off = nothing moves on its own.
AUTO_CLOSED_LOST = "auto_closed_lost_on"
# 2026-12-15 (Alan): somebody who texts, calls or leaves a voicemail without
# filling a form becomes a New Lead on their own, with what they told us
# already filled in (services/inbound_lead.py). Off = form leads only.
INBOUND_NEW_LEADS = "inbound_new_leads_on"
# 2026-12-15 (Alan): ten minutes after a customer pays online, a thank-you
# text with their receipt, plus their fence photos and the Google review link
# when the invoice asks for one (services/paid_thanks.py). Off = no text.
PAID_THANKS_TEXT = "paid_thanks_text_on"
# 2026-12-18 (Alan): a mistyped address gets fixed by itself when Google is
# sure it's the same house (same house number, a near spelling of the street),
# on the lead and the GHL contact, with what they typed kept on the lead
# (services/address_check.py). Off = the lead page only suggests the fix.
ADDRESS_AUTOFIX = "address_autofix_on"

# Numeric settings (system_config), not switches.
CALL_CONSOLIDATION_DAYS = "call_consolidation_days"
CALL_CONSOLIDATION_DAYS_DEFAULT = 2.0

# 2026-12-21 (Alan): anybody who writes to A&T's Pressure Washing about a
# fence is copied to Sterling's GHL and put on New lead with what they said
# filled in. Nothing is sent to them (services/at_fence_handoff.py). On by
# default because Alan asked for it to just happen; off = A&T's stay put.
AT_FENCE_HANDOFF = "at_fence_handoff_on"
# 2026-12-21 (Alan): and Sterling texts them first, saying we got their
# message at A&T's, we're the sister company, and asking for the address and
# sides. Rides the first-text outbox, so dashboard_first_text_on and
# followup_master_on must be on too.
AT_FENCE_INTRO_TEXT = "at_fence_intro_text_on"
# 2026-12-21 (Alan): spam (lead sellers, marketing, software, funding,
# insurance, scams, robocalls, login codes) texting or calling Sterling or
# A&T's is deleted from GoHighLevel by itself (services/spam_filter.py).
SPAM_DELETE = "spam_delete_on"
# 2026-12-21 (Alan): a new number that calls without leaving a message gets
# three texts ("sorry we just missed your call..."), and is deleted from
# GoHighLevel on day 4 if they never answer (services/missed_call.py).
# followup_master_on must be on too.
MISSED_CALL_TEXTS = "missed_call_texts_on"

# 2026-12-26: the VA work queue (services/sales_desk.py). All off.
#   sales_desk_on         the Queue tab on the On call page and its endpoints
#   sales_desk_alerts_on  one text to Alan when a promised call-back is missed
#   reply_hold_on         a customer's reply pauses Sequence A/B messages until
#                         a person says what happens next
#   email_opt_out_on      an emailed "unsubscribe" is a STOP the moment we read it
#   no_send_days_on       no automated follow-ups on the owner's no-send days
#                         (services/no_send_days.py)
SALES_DESK = "sales_desk_on"
SALES_DESK_ALERTS = "sales_desk_alerts_on"
REPLY_HOLD = "reply_hold_on"
EMAIL_OPT_OUT = "email_opt_out_on"
NO_SEND_DAYS = "no_send_days_on"
# 2026-12-28: the three-column Sales Command Center (api/sales_board3.py). Off.
#   sales_board3_on       New leads / Specialist call-backs / Follow-up calls, and
#                         who may see which (needs sales_desk_on)
#   va_calls_on           follow-ups that really went out make calls for the rep
#                         (services/va_calls.py). Only ones sent after it is on
SALES_BOARD3 = "sales_board3_on"
VA_CALLS = "va_calls_on"

_DEFAULTS = {
    SALES_BOARD3: "false",
    VA_CALLS: "false",
    SALES_DESK: "false",
    SALES_DESK_ALERTS: "false",
    REPLY_HOLD: "false",
    EMAIL_OPT_OUT: "false",
    NO_SEND_DAYS: "false",
    AT_FENCE_HANDOFF: "true",
    AT_FENCE_INTRO_TEXT: "true",
    SPAM_DELETE: "true",
    MISSED_CALL_TEXTS: "true",
    CLOSER_ROUTING: "false",
    DASHBOARD_OWNS_NEW_LEADS: "false",
    DASHBOARD_FIRST_TEXT: "false",
    FOLLOWUP_SHADOW: "true",
    HISTORICAL_RECOVERY: "false",
    META_CAPI: "false",
    FOLLOWUP_MASTER: "false",
    SALES_OUTBOX_SENDER: "false",
    GHL_OPPORTUNITY_SYNC: "false",
    CHANNEL_PREFS: "false",
    ESTIMATE_VERSIONS: "false",
    ESTIMATE_QUALITY_BLOCK: "false",
    ESTIMATE_CORRECTIONS: "false",
    FINAL_PAYMENT_WON: "false",
    CALL_CONSOLIDATION: "false",
    PROJECT_EXAMPLES: "false",
    PROJECT_EXAMPLES_PRICE_BAND: "false",
    ESTIMATE_SEND_SALES_BOARD: "false",
    AUTO_CLOSED_LOST: "false",
    INBOUND_NEW_LEADS: "false",
    PAID_THANKS_TEXT: "false",
    ADDRESS_AUTOFIX: "false",
}


def is_on(db, key: str) -> bool:
    """True when the switch is on. Unknown or unreadable = its safe default."""
    from database import SystemConfig
    try:
        raw = SystemConfig.get(db, key, _DEFAULTS.get(key, "false"))
    except Exception:  # noqa: BLE001 - a broken read must fail safe
        raw = _DEFAULTS.get(key, "false")
    return str(raw or "").strip().lower() in ("1", "true", "on", "yes")


def all_flags(db) -> dict:
    return {k: is_on(db, k) for k in _DEFAULTS}


def number(db, key: str, default: float) -> float:
    """A numeric setting from system_config; unreadable or bad = default."""
    from database import SystemConfig
    try:
        raw = SystemConfig.get(db, key, str(default))
        val = float(str(raw).strip())
        return val if val > 0 else default
    except Exception:  # noqa: BLE001
        return default
