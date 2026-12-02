"""Sales-sprint switches (2026-12-01). Every new sales behaviour ships off
and is turned on from system_config without a deploy, one at a time:

  closer_routing_on         new leads go to an Available closer (Alan/Amy) with a claim lock
  dashboard_owns_new_leads  new estimates are followed up by the dashboard, never GHL tags
  followup_shadow           the engine logs what it would send and sends nothing
  historical_recovery_on    recovery cohorts may be enrolled
  meta_capi_on              Meta Conversions API events are sent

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

_DEFAULTS = {
    CLOSER_ROUTING: "false",
    DASHBOARD_OWNS_NEW_LEADS: "false",
    FOLLOWUP_SHADOW: "true",
    HISTORICAL_RECOVERY: "false",
    META_CAPI: "false",
    FOLLOWUP_MASTER: "false",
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
