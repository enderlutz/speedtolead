"""The 5-stage sales pipeline (sprint 2026-12-01, WS-BE3).

    new_lead -> info_needed | estimate_sent | closed
    info_needed -> estimate_sent | closed
    estimate_sent -> won | closed
    won, closed: terminal (admin override only)

`transition()` is the only place `lead.sales_stage` changes. Every change
writes a `sales_audit_log` row. For leads the dashboard owns
(`lead.sales_owner == 'dashboard'`) it also mirrors the stage onto GHL's
TOTAL pipeline and runs the follow-up side effects (Sequence A on
info_needed, stop on won/closed, A -> B hand-over on estimate_sent).

WON is a payment fact, not an opinion: it is reached only through
`on_payment()` (called from after_pay_hooks.on_paid) or an admin override.

GHL-owned leads (the default) are untouched by every hook here, except that a
payment on a lead that already carries a sales_stage records WON locally.

The follow-up engine (BE2: enroll / stop_runs / on_inbound_message) and the
eligibility gate (BE2: can_send) are imported lazily, so this module works
before they land and tests can stub them.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone

import clock
from services import pipeline_stages as ps

logger = logging.getLogger(__name__)

STAGES = ps.SALES_STAGES
TERMINAL = ("won", "closed")
ALLOWED: dict[str, set[str]] = {
    "new_lead": {"info_needed", "estimate_sent", "closed"},
    "info_needed": {"estimate_sent", "closed"},
    "estimate_sent": {"won", "closed"},
    "won": set(),
    "closed": set(),
}
CLOSED_REASONS = (
    "lost_declined", "hired_competitor", "diy", "not_interested", "expired_365",
    "opted_out", "invalid_contact", "duplicate", "spam",
)
B_CUTOFF_HOUR_CT = 20          # end of day 0 = 8 PM Houston
B_MIN_AGE = timedelta(hours=6)  # ...or six hours after the estimate went out  # clock-check: allow (a duration, not a tz offset)
TOTAL_OPP_EVENT = "total_opportunity"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def is_dashboard_owned(lead) -> bool:
    return lead is not None and (getattr(lead, "sales_owner", "") or "ghl") == "dashboard"


# ── audit ────────────────────────────────────────────────────────────────

def audit(db, lead_id: str, *, actor: str, event: str, from_value: str = "",
          to_value: str = "", reason: str = "") -> None:
    from database import SalesAuditLog
    db.add(SalesAuditLog(
        id=str(uuid.uuid4()), lead_id=lead_id or "", actor=actor or "", event=event,
        from_value=from_value or "", to_value=to_value or "", reason=reason or "", at=_now(),
    ))


# ── rules ────────────────────────────────────────────────────────────────

def can_transition(frm: str, to: str, *, via_payment: bool = False,
                   override: bool = False) -> tuple[bool, str]:
    """(allowed, why). A blank current stage counts as new_lead."""
    frm = frm or "new_lead"
    if to not in STAGES:
        return False, "unknown_stage"
    if frm == to:
        return False, "same_stage"
    if override:
        return True, "override"
    if to == "won":
        if not via_payment:
            return False, "won_only_via_payment"
        return (frm != "won"), "payment"
    if frm in TERMINAL:
        return False, "terminal"
    if to in ALLOWED.get(frm, set()):
        return True, "ok"
    return False, "not_allowed"


# ── follow-up engine (BE2) — lazy, never raises ─────────────────────────

def _engine_call(name: str, *args, **kwargs):
    try:
        from services import followup_engine
        fn = getattr(followup_engine, name, None)
    except Exception as e:  # noqa: BLE001
        logger.warning("followup_engine unavailable for %s: %s", name, e)
        return None
    if fn is None:
        logger.warning("followup_engine.%s not available yet; skipped", name)
        return None
    try:
        return fn(*args, **kwargs)
    except Exception as e:  # noqa: BLE001 - a follow-up hiccup never blocks a stage change
        logger.warning("followup_engine.%s failed: %s", name, e)
        return None


def _side_effects(db, lead, frm: str, to: str, reason: str) -> None:
    if to == "info_needed":
        _engine_call("enroll", db, lead, "A", classification=1, anchor_at=_now())
    elif to == "estimate_sent":
        # A ends; B is enrolled at the end of day 0 by enroll_due_b().
        _engine_call("stop_runs", db, lead, "moved_to_B", families=("A",))
    elif to == "won":
        _engine_call("stop_runs", db, lead, "won")
    elif to == "closed":
        _engine_call("stop_runs", db, lead, "closed")


# ── GHL TOTAL mirror ─────────────────────────────────────────────────────

def total_opportunity_id(db, lead) -> str:
    """The lead's opportunity on TOTAL: its own card when it came from TOTAL
    (pipeline_version v3), else the one the dashboard created (kept in the
    audit log, since leads have no column for a second opportunity)."""
    if (lead.pipeline_version or "") == ps.PIPELINE_VERSION_TOTAL and lead.ghl_opportunity_id:
        return lead.ghl_opportunity_id
    from database import SalesAuditLog
    row = (db.query(SalesAuditLog)
           .filter(SalesAuditLog.lead_id == lead.id, SalesAuditLog.event == TOTAL_OPP_EVENT)
           .order_by(SalesAuditLog.at.desc()).first())
    return (row.to_value or "") if row else ""


def _signature_value(db, lead_id: str) -> float:
    import json
    from database import Estimate
    rows = (db.query(Estimate).filter(Estimate.lead_id == lead_id)
            .order_by(Estimate.created_at.desc()).all())
    rows.sort(key=lambda e: (e.status in ("sent", "closed"), e.sent_at or "", e.created_at or ""), reverse=True)
    for e in rows:
        try:
            tiers = json.loads(e.tiers) if isinstance(e.tiers, str) else (e.tiers or {})
            sig = float((tiers or {}).get("signature") or 0)
        except (ValueError, TypeError):
            sig = 0.0
        if sig > 0:
            return sig
    return 0.0


def push_total_stage(db, lead, stage: str, *, actor: str = "system") -> bool:
    """Move (or create) the lead's TOTAL card at `stage`. Best-effort; the
    outcome is written to the audit log. Never touches pipelines A or B."""
    from services import ghl as ghl_api
    stage_id = ps.total_stage_id(db, stage)
    if not stage_id:
        return False
    opp_id = total_opportunity_id(db, lead)
    ok = False
    try:
        if opp_id:
            ok = bool(ghl_api.update_opportunity_stage(opp_id, stage_id, lead.ghl_location_id or None))
        elif lead.ghl_contact_id and lead.ghl_location_id:
            new_id = ghl_api.create_opportunity(
                location_id=lead.ghl_location_id,
                pipeline_id=ps.TOTAL_PIPELINE_ID,
                pipeline_stage_id=stage_id,
                contact_id=lead.ghl_contact_id,
                name=lead.contact_name or "Fence staining",
                monetary_value=_signature_value(db, lead.id),
            )
            if new_id:
                audit(db, lead.id, actor=actor, event=TOTAL_OPP_EVENT, to_value=new_id,
                      reason=f"created on TOTAL at {stage}")
                opp_id, ok = new_id, True
    except Exception as e:  # noqa: BLE001
        logger.warning("TOTAL stage push failed for %s: %s", lead.id, e)
        ok = False
    if ok and (lead.pipeline_version or "") == ps.PIPELINE_VERSION_TOTAL:
        # A TOTAL lead's own stage column follows, so the poller sees no change.
        lead.ghl_pipeline_stage_id = stage_id
    audit(db, lead.id, actor=actor, event="ghl_total_push", to_value=stage_id,
          reason="ok" if ok else "failed")
    return ok


# ── the state machine ────────────────────────────────────────────────────

def transition(db, lead, to: str, *, actor: str, reason: str = "",
               override: bool = False, via_payment: bool = False,
               commit: bool = True) -> bool:
    """Move `lead` to `to`. Returns False (and changes nothing) when the move
    is not allowed. See the module docstring for the rules."""
    if lead is None:
        return False
    frm = lead.sales_stage or ""
    ok, why = can_transition(frm, to, via_payment=via_payment, override=override)
    if not ok:
        if why != "same_stage":
            logger.info("sales_stage: %s %s -> %s refused (%s)", lead.id, frm or "-", to, why)
        return False
    lead.sales_stage = to
    lead.sales_stage_at = _now()
    if to == "closed":
        lead.closed_reason = reason or lead.closed_reason or "unspecified"
    audit(db, lead.id, actor=actor, event="stage", from_value=frm, to_value=to,
          reason=(f"override: {reason}" if override and why == "override" else reason))
    db.flush()
    if is_dashboard_owned(lead):
        _side_effects(db, lead, frm, to, reason)
        push_total_stage(db, lead, to, actor=actor)
    if commit:
        db.commit()
    return True


# ── hooks ────────────────────────────────────────────────────────────────

def on_payment(db, lead, kind: str, *, actor: str = "payment") -> bool:
    """A deposit or full payment landed (after_pay_hooks.on_paid). WON for any
    lead already on the 5-stage board, and for every dashboard-owned lead.
    GHL-owned leads without a stage are left alone."""
    if lead is None or kind not in ("deposit", "full"):
        return False
    if not (lead.sales_stage or is_dashboard_owned(lead)):
        return False
    return transition(db, lead, "won", actor=actor, reason=f"paid {kind}", via_payment=True)


def stamp_new_lead(db, lead, *, actor: str = "intake") -> bool:
    """At creation: when `dashboard_owns_new_leads` is on, the dashboard owns
    the lead and it starts at new_lead. Off (default) = nothing changes.
    Does not commit; the creating code commits."""
    try:
        from services import sales_flags
        if not sales_flags.is_on(db, sales_flags.DASHBOARD_OWNS_NEW_LEADS):
            return False
    except Exception:  # noqa: BLE001
        return False
    lead.sales_owner = "dashboard"
    lead.sales_stage = "new_lead"
    lead.sales_stage_at = _now()
    audit(db, lead.id, actor=actor, event="owner", from_value="ghl", to_value="dashboard",
          reason="dashboard_owns_new_leads")
    audit(db, lead.id, actor=actor, event="stage", from_value="", to_value="new_lead", reason="created")
    return True


def after_new_lead_committed(db, lead, *, actor: str = "intake") -> None:
    """Put a freshly stamped dashboard lead's card on TOTAL. Best-effort."""
    if not is_dashboard_owned(lead) or lead.sales_stage != "new_lead":
        return
    try:
        if (lead.pipeline_version or "") == ps.PIPELINE_VERSION_TOTAL and lead.ghl_opportunity_id:
            return  # its own card already sits on TOTAL
        push_total_stage(db, lead, "new_lead", actor=actor)
        db.commit()
    except Exception as e:  # noqa: BLE001
        logger.warning("TOTAL card for new lead %s failed: %s", lead.id, e)
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass


def mark_estimate_sent(db, lead, *, actor: str = "system") -> bool:
    """Estimate delivered. Dashboard-owned leads only."""
    if not is_dashboard_owned(lead):
        return False
    try:
        return transition(db, lead, "estimate_sent", actor=actor, reason="estimate delivered")
    except Exception as e:  # noqa: BLE001 - the customer already has the estimate
        logger.warning("estimate_sent transition failed for %s: %s", getattr(lead, "id", "?"), e)
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        return False


def mark_info_needed(db, lead, *, actor: str = "system", reason: str = "asked for address") -> bool:
    if not is_dashboard_owned(lead):
        return False
    return transition(db, lead, "info_needed", actor=actor, reason=reason)


def estimate_sms_allowed(db, lead) -> tuple[bool, str]:
    """May the staff-sent estimate text go out? GHL-owned leads: always (no
    change from today). Dashboard-owned: eligibility.can_send(automated=False);
    until BE2's gate lands, a do-not-contact lead is still refused."""
    if not is_dashboard_owned(lead):
        return True, "ok"
    try:
        from services import eligibility
    except Exception:  # noqa: BLE001
        eligibility = None
    if eligibility is not None and hasattr(eligibility, "can_send"):
        try:
            ok, why = eligibility.can_send(db, lead, "sms", automated=False)
            return bool(ok), str(why or ("ok" if ok else "blocked"))
        except Exception as e:  # noqa: BLE001
            logger.warning("eligibility.can_send failed for %s: %s", lead.id, e)
    if getattr(lead, "do_not_contact", False):
        return False, "dnc"
    return True, "ok"


def on_inbound(db, lead, body: str, *, message_id: str = "") -> None:
    """Every new inbound customer text, on every path (webhook, poller,
    fast_sync). BE2's on_inbound_message does the deterministic STOP check;
    the reply task is for dashboard-owned leads only, so a GHL-owned lead's
    text is passed on only when it is a STOP-list opt-out."""
    if lead is None:
        return
    if not is_dashboard_owned(lead):
        # GHL-owned: GHL handles STOP itself and its DND is mirrored into
        # do_not_contact (contact_mirror), so nothing new happens here until the
        # dashboard owns the lead (safety review 2026-12-01).
        return
    _engine_call("on_inbound_message", db, lead, body or "", message_id=message_id or "")


# ── derive (backfill / reconciliation — no writes) ───────────────────────

_DECLINED_STAGE_IDS = {
    "f207a600-81c9-4150-941c-e977ea876929",   # A DECLINED ESTIMATE
    "b5f54570-4077-4d83-97e7-328201373930",   # B DECLINED ESTIMATE
}
_ADDRESS_STAGE_IDS = {
    "86fd0197-38ee-4999-bd26-4cf175aeba6b", "92585169-bbc1-42c5-945d-63caf780e0b1",   # A
    "43a325dd-76ba-4aaf-aba1-f950ac2dd187", "a7f4039b-0425-492e-a50b-30bf37ad432f",   # B
}
_SAID_NO_STATUSES = {"lost", "declined", "dead", "not_interested"}


def _is_paid(db, lead) -> bool:
    from database import PayLink
    if getattr(lead, "deposit_paid_at", None) or (getattr(lead, "deposit_status", "") or "") == "paid":
        return True
    row = (db.query(PayLink)
           .filter(PayLink.lead_id == lead.id, PayLink.kind.in_(("deposit", "full")))
           .filter((PayLink.status == "paid") | (PayLink.paid_at.isnot(None)))
           .first())
    return row is not None


def _estimate_sent_at(db, lead) -> str:
    from database import Estimate
    rows = (db.query(Estimate.sent_at)
            .filter(Estimate.lead_id == lead.id, Estimate.sent_at.isnot(None), Estimate.sent_at != "")
            .all())
    vals = sorted(r[0] for r in rows if r[0])
    return vals[-1] if vals else ""


def derive_stage(db, lead) -> str:
    """The 5-stage value the existing data says this lead is in. Reads only."""
    from database import Estimate
    if _is_paid(db, lead):
        return "won"
    stage_id = lead.ghl_pipeline_stage_id or ""
    if (getattr(lead, "do_not_contact", False)
            or (lead.closed_reason or "")
            or (lead.status or "") in _SAID_NO_STATUSES
            or stage_id in _DECLINED_STAGE_IDS
            or stage_id == ps.TOTAL_STAGE_CLOSED):
        return "closed"
    sent = (db.query(Estimate.id)
            .filter(Estimate.lead_id == lead.id)
            .filter((Estimate.status.in_(("sent", "closed"))) | (Estimate.sent_at.isnot(None)))
            .first())
    if sent is not None or (lead.status or "") == "sent" or (lead.kanban_column or "") == "estimate_sent":
        return "estimate_sent"
    if (lead.kanban_column or "") in ("no_address", "needs_info") or stage_id in _ADDRESS_STAGE_IDS:
        return "info_needed"
    return "new_lead"


# ── Sequence B at the end of day 0 ───────────────────────────────────────

def _talked_60s(db, lead_id: str) -> bool:
    from database import CallRecording
    row = (db.query(CallRecording.id)
           .filter(CallRecording.lead_id == lead_id,
                   CallRecording.is_voicemail.is_(False),
                   CallRecording.duration_seconds >= 60)
           .first())
    return row is not None


def _b_due(sent_at: str, now: datetime) -> bool:
    sent = clock.parse_iso(sent_at)
    if sent is None:
        return False
    if now - sent >= B_MIN_AGE:
        return True
    now_ct = now.astimezone(clock.CENTRAL)
    cutoff = now_ct.replace(hour=B_CUTOFF_HOUR_CT, minute=0, second=0, microsecond=0)
    return now_ct >= cutoff and sent.astimezone(clock.CENTRAL) < cutoff


def enroll_due_b(db, now: datetime | None = None) -> list[dict]:
    """Enroll dashboard-owned estimate_sent leads into Sequence B once day 0 is
    over (8 PM Houston, or six hours after the send). Class 3 if anyone talked
    with them for a minute or more (not a voicemail), else class 2 — the same
    sequence either way. Skips leads that ever had a B run, a sale, or
    do-not-contact. Returns what it enrolled."""
    from database import Lead, FollowUpRun
    now = now or clock.now_utc()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    out: list[dict] = []
    leads = (db.query(Lead)
             .filter(Lead.sales_owner == "dashboard", Lead.sales_stage == "estimate_sent")
             .all())
    for lead in leads:
        if getattr(lead, "do_not_contact", False) or getattr(lead, "is_test", False):
            continue
        # Any earlier B run (open, finished or stopped) means day 0 already
        # ended for this estimate: never restart B from the top.
        any_b = (db.query(FollowUpRun.id)
                 .filter(FollowUpRun.lead_id == lead.id, FollowUpRun.family == "B",
                         FollowUpRun.test_mode.isnot(True))
                 .first())
        if any_b is not None:
            continue
        if _is_paid(db, lead):
            continue
        sent_at = _estimate_sent_at(db, lead) or (lead.sales_stage_at or "")
        if not sent_at or not _b_due(sent_at, now):
            continue
        cls = 3 if _talked_60s(db, lead.id) else 2
        run = _engine_call("enroll", db, lead, "B", classification=cls, anchor_at=sent_at)
        if run is not None:
            audit(db, lead.id, actor="system", event="enroll_b", to_value=str(cls), reason=f"anchor {sent_at}")
            out.append({"lead_id": lead.id, "classification": cls, "anchor_at": sent_at})
    if out:
        db.commit()
    return out


def enroll_due_b_tick() -> list[dict]:
    """Loop entry point (opens its own session)."""
    from database import get_db
    db = get_db()
    try:
        return enroll_due_b(db)
    except Exception as e:  # noqa: BLE001
        logger.warning("enroll_due_b tick failed: %s", e)
        db.rollback()
        return []
    finally:
        db.close()
