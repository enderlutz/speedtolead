"""The six-stage sales pipeline (sprint 2026-12-01 WS-BE3; six stages and
the Sterling Sales retarget in Phase 2B, 2026-12-02).

    new_lead -> info_needed | estimate_sent | closed
    info_needed -> estimate_sent | closed | campaign_completed
    estimate_sent -> closed | campaign_completed        (won: payment/override only)
    won, closed, campaign_completed: terminal (override, or a verified new
    inquiry through reopen_on_new_inquiry)

Stored keys stay 'estimate_sent' and 'closed'; the brief's names
'estimate_presented' and 'closed_lost' are accepted everywhere as aliases
(pipeline_stages.normalize_stage). Closed Lost always needs a reason.
Won is reached only through services/sale_lifecycle.py (verified money or
an authorized override). GHL mirroring goes through the durable outbox
(services/sales_outbox.py), never a direct HTTP call from a transition.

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
TERMINAL = ("won", "closed", "campaign_completed")
ALLOWED: dict[str, set[str]] = {
    "new_lead": {"info_needed", "estimate_sent", "closed"},
    "info_needed": {"estimate_sent", "closed", "campaign_completed"},
    "estimate_sent": {"won", "closed", "campaign_completed"},
    "won": set(),
    "closed": set(),
    "campaign_completed": set(),
}
CLOSED_REASONS = (
    "lost_declined", "hired_competitor", "diy", "not_interested", "expired_365",
    "opted_out", "invalid_contact", "duplicate", "spam",
)  # no "cancelled after sale": a paid customer who cancels stays Closed Won at what they paid (Alan 2026-12-13).
# Suggested list; any documented reason is accepted (owner approves the final list).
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
    """(allowed, why). A blank current stage counts as new_lead. Aliases
    (estimate_presented, closed_lost) are accepted."""
    frm = ps.normalize_stage(frm) or "new_lead"
    to = ps.normalize_stage(to) or (to or "")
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
        # A ends; B starts NOW, at delivery (Alan 2026-12-10: follow-up 1 is
        # 5 minutes after the estimate, follow-up 2 an hour after, so waiting
        # for the end of day 0 skipped both). enroll_due_b() stays as the
        # catch-up for a send whose enrollment didn't go through.
        _engine_call("stop_runs", db, lead, "moved_to_B", families=("A",))
        enroll_b_now(db, lead)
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


def _tier_price(db, lead_id: str, package: str) -> float:
    """`package`'s price on the lead's newest sent estimate (else newest)
    that has one; 0 when none does."""
    import json
    from database import Estimate
    rows = (db.query(Estimate).filter(Estimate.lead_id == lead_id)
            .order_by(Estimate.created_at.desc()).all())
    rows.sort(key=lambda e: (e.status in ("sent", "closed"), e.sent_at or "", e.created_at or ""), reverse=True)
    for e in rows:
        try:
            tiers = json.loads(e.tiers) if isinstance(e.tiers, str) else (e.tiers or {})
            price = float((tiers or {}).get(package) or 0)
        except (ValueError, TypeError):
            price = 0.0
        if price > 0:
            return price
    return 0.0


def _signature_value(db, lead_id: str) -> float:
    return _tier_price(db, lead_id, "signature")


def package_said(db, lead_id: str) -> str:
    """The package the customer last told us on a call they want
    (essential | signature | legacy), or "" when they never said."""
    from database import CallIntent
    row = (db.query(CallIntent.package_wanted)
           .filter(CallIntent.lead_id == lead_id, CallIntent.package_wanted.isnot(None),
                   CallIntent.package_wanted != "")
           .order_by(CallIntent.call_at.desc(), CallIntent.created_at.desc()).first())
    return (row[0] or "") if row else ""


def presented_value(db, lead_id: str) -> tuple[float, str]:
    """(value, package) of an estimate not yet sold. Alan 2026-12-10: the
    package the customer told us on a call they want; Signature when they
    never said (or that package has no price on the estimate)."""
    said = package_said(db, lead_id)
    if said and said != "signature":
        price = _tier_price(db, lead_id, said)
        if price > 0:
            return price, said
    return _signature_value(db, lead_id), "signature"


def value_changed(db, lead) -> bool:
    """The deal value may have moved (a call named a package): re-push the
    Sterling Sales card when the dashboard runs this lead at Estimate
    Presented. Does nothing for GHL-owned leads or sold ones."""
    if lead is None or not is_dashboard_owned(lead) or (lead.sales_stage or "") != "estimate_sent":
        return False
    return push_sales_stage(db, lead, actor="call_package")


def push_sales_stage(db, lead, stage: str = "", *, actor: str = "system") -> bool:
    """Queue the lead's Sterling Sales state (stage + native status + value
    + assigned user) in the durable outbox. The outbox sender is off unless
    its switches are on. One exception (Alan 2026-12-10): with
    estimate_send_sales_board_on, Estimate Presented is pushed to GHL right
    away, so the card lands in the right column the moment the estimate goes
    out (the lead's A/B card is MOVED there, not copied)."""
    try:
        from services import sales_outbox
        row = sales_outbox.enqueue_opportunity_sync(db, lead, reason=f"{stage or lead.sales_stage}:{actor}")
    except Exception as e:  # noqa: BLE001 - a queue hiccup never blocks a stage change
        logger.warning("Sterling Sales sync queue failed for %s: %s", getattr(lead, "id", "?"), e)
        return False
    if row is not None and (stage or lead.sales_stage) == "estimate_sent" and _send_board_on(db):
        try:
            sales_outbox.send_now(db, row, lead)
        except Exception as e:  # noqa: BLE001 - the row stays queued for the sender
            logger.warning("Sterling Sales push failed for %s: %s", getattr(lead, "id", "?"), e)
    return row is not None


def _send_board_on(db) -> bool:
    try:
        from services import sales_flags
        return sales_flags.is_on(db, sales_flags.ESTIMATE_SEND_SALES_BOARD)
    except Exception:  # noqa: BLE001
        return False


# ── the lead page's Send (Alan 2026-12-10) ───────────────────────────────

FOLLOWUPS_EVENT = "followups"


def followups_off(db, lead) -> bool:
    """True when the last Send on this lead had the follow-ups switch OFF."""
    from database import SalesAuditLog
    row = (db.query(SalesAuditLog)
           .filter(SalesAuditLog.lead_id == lead.id, SalesAuditLog.event == FOLLOWUPS_EVENT)
           .order_by(SalesAuditLog.at.desc()).first())
    return bool(row) and (row.to_value or "") == "off"


def take_over_on_send(db, lead, *, followups: bool, actor: str = "system") -> bool:
    """Send pressed with estimate_send_sales_board_on: the dashboard owns the
    lead from here (no GHL 'estimate sent' tag, no A/B follow-ups), and the
    follow-ups choice is recorded. The stage itself moves only once the
    estimate is delivered (mark_estimate_sent). Does not commit."""
    if lead is None:
        return False
    if not is_dashboard_owned(lead):
        audit(db, lead.id, actor=actor, event="owner", from_value=lead.sales_owner or "ghl",
              to_value="dashboard", reason="estimate send")
        lead.sales_owner = "dashboard"
    if not (lead.sales_stage or ""):
        lead.sales_stage = "new_lead"
        lead.sales_stage_at = _now()
        audit(db, lead.id, actor=actor, event="stage", from_value="", to_value="new_lead",
              reason="estimate send")
    want = "on" if followups else "off"
    was = "off" if followups_off(db, lead) else "on"
    audit(db, lead.id, actor=actor, event=FOLLOWUPS_EVENT, from_value=was, to_value=want,
          reason="estimate send switch")
    if not followups:
        _engine_call("stop_runs", db, lead, "followups_off", families=("B",))
    return True


# ── the follow-ups switch after Send (Alan, 2026-12-19) ─────────────────
# "Even after I send it ... a button on estimate sent where I can turn
# follow-ups off ... like a switch." The lead stays in Estimate Presented;
# only Sequence B's texts stop. Off pauses the open B run where it is and
# records "off", so day-end enrollment never starts one either. On picks it
# back up: steps more than 24 h late are skipped by the engine, never sent
# in a burst. A run held for another reason (customer replied, opted out,
# paid) is never restarted by this switch.

SWITCH_REASON = "followups_off"
# A run paused by hand in the lead page's follow-up panel is a person's
# "off" too, so the switch can turn it back on.
_SWITCH_REASONS = (SWITCH_REASON, "manual")
_B_PAUSABLE = ("active", "deferred")


def _b_runs(db, lead):
    from database import FollowUpRun
    return (db.query(FollowUpRun)
            .filter(FollowUpRun.lead_id == lead.id, FollowUpRun.family == "B",
                    FollowUpRun.test_mode.isnot(True))
            .order_by(FollowUpRun.started_at.desc())
            .all())


def followups_state(db, lead) -> dict:
    """What the lead page's switch shows. on = texts can still go out."""
    runs = _b_runs(db, lead)
    run = runs[0] if runs else None
    off = followups_off(db, lead)
    stage = ps.normalize_stage(lead.sales_stage or "") if lead is not None else ""
    out = {"on": False, "state": "none", "why": "", "next_due_at": "", "can_switch": True}
    if run is None:
        if stage != "estimate_sent" or not is_dashboard_owned(lead):
            out.update(state="none", can_switch=False,
                       why="Follow-ups start when an estimate is sent from here.")
        elif off:
            out.update(state="off", why="Off. No follow-up texts will go out.")
        else:
            out.update(on=True, state="starting", why="On. They start tonight after the send day ends.")
        return out
    reason = run.paused_reason or ""
    if run.status in _B_PAUSABLE and not off:
        out.update(on=True, state="running", next_due_at=run.next_due_at or "",
                   why="On. The next follow-up goes out on schedule.")
    elif (run.status == "paused" and reason in _SWITCH_REASONS) or \
            (run.status == "stopped" and reason == SWITCH_REASON) or off:
        out.update(state="off", why="Off. No follow-up texts will go out.")
    elif run.status == "completed":
        out.update(state="finished", can_switch=False, why="All follow-ups already went out.")
    else:
        out.update(state="held", can_switch=False,
                   why=f"Stopped by the system ({reason or run.status}). The switch can't restart it.")
    return out


def set_followups(db, lead, on: bool, *, actor: str) -> dict:
    """Turn the lead's Sequence B off (pause) or back on. Commits."""
    from services import followup_engine as fe
    was = "off" if followups_off(db, lead) else "on"
    if on:
        if getattr(lead, "do_not_contact", False):
            raise ValueError("They are on do-not-contact. Follow-ups can't go back on.")
        if _is_paid(db, lead):
            raise ValueError("They already paid. Follow-ups stay off.")
        if ps.normalize_stage(lead.sales_stage or "") != "estimate_sent":
            raise ValueError("Follow-ups only run while the estimate is out (Estimate Presented).")
    audit(db, lead.id, actor=actor, event=FOLLOWUPS_EVENT, from_value=was,
          to_value="on" if on else "off", reason="switch after send")
    now_dt = datetime.now(timezone.utc)
    for run in _b_runs(db, lead):
        if not on and run.status in _B_PAUSABLE:
            run.status = "paused"
            run.paused_reason = SWITCH_REASON
            fe._family_event(db, run, "paused", {"reason": SWITCH_REASON, "by": actor})
        elif on and ((run.status == "paused" and run.paused_reason in _SWITCH_REASONS)
                     or (run.status == "stopped" and run.paused_reason == SWITCH_REASON)):
            du = fe._parse_iso(run.deferred_until or "") if getattr(run, "deferred_until", "") else None
            if du is not None and du.tzinfo is None:
                du = du.replace(tzinfo=timezone.utc)
            run.status = "deferred" if (du and du > now_dt) else "active"
            run.paused_reason = ""
            run.completed_at = ""
            run.next_due_at = _now()
            fe._family_event(db, run, "resumed", {"reason": "followups_on", "by": actor})
    db.commit()
    if on and not _b_runs(db, lead):
        enroll_b_now(db, lead)
        db.commit()
    return followups_state(db, lead)


# Backward-compatible name (sprint 2026-12-01 called the board TOTAL).
push_total_stage = push_sales_stage


def observe_ghl_stage(db, lead, ghl_stage_id: str) -> str:
    """The poller saw this lead's Sterling Sales card on `ghl_stage_id`. A GHL
    drag is never a sales fact (and never a payment): sales_stage is not
    changed. A mismatch goes to the review queue and the desired state is
    re-queued so the next permitted push restores it. Returns the mapped
    stage ('' when unknown)."""
    mapped = ps.GHL_TO_SALES_STAGE.get(ghl_stage_id or "", "")
    if not mapped or mapped == (lead.sales_stage or ""):
        return mapped
    from services import sale_lifecycle as sl
    note = "Moved in GHL; the dashboard did not follow."
    if mapped == "won" and not sl.has_open_sale(db, lead):
        note = "Dragged to Closed Won in GHL with no verified payment or override: not a sale."
    sl.review(db, "ghl_stage_conflict", f"ghl_conflict:{lead.id}:{ghl_stage_id}:{lead.sales_stage or ''}",
              lead_id=lead.id, detail={"ghl_stage": mapped, "dashboard_stage": lead.sales_stage or "",
                                       "note": note})
    audit(db, lead.id, actor="ghl_poller", event="ghl_stage_conflict", from_value=lead.sales_stage or "",
          to_value=mapped, reason=note)
    push_sales_stage(db, lead, lead.sales_stage or "", actor="ghl_conflict")
    return mapped


# ── the state machine ────────────────────────────────────────────────────

def transition(db, lead, to: str, *, actor: str, reason: str = "",
               override: bool = False, via_payment: bool = False,
               commit: bool = True) -> bool:
    """Move `lead` to `to`. Returns False (and changes nothing) when the move
    is not allowed. See the module docstring for the rules."""
    if lead is None:
        return False
    frm = lead.sales_stage or ""
    to = ps.normalize_stage(to) or to
    ok, why = can_transition(frm, to, via_payment=via_payment, override=override)
    if ok and to == "closed" and not (reason or "").strip():
        ok, why = False, "reason_required"   # Closed Lost needs a documented reason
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
        push_sales_stage(db, lead, to, actor=actor)
    if commit:
        db.commit()
    return True


# ── hooks ────────────────────────────────────────────────────────────────

def on_payment(db, lead, kind: str, *, actor: str = "payment") -> bool:
    """Stage half of a verified deposit/full payment: WON for any lead already
    on the board, and for every dashboard-owned lead. GHL-owned leads without
    a stage are left alone. Since Phase 2A the sale lifecycle
    (services/sale_lifecycle.py) is the caller; nothing in the payment paths
    calls this directly any more."""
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


def mark_estimate_sent(db, lead, *, actor: str = "system", estimate_id: str = "") -> bool:
    """Estimate SUCCESSFULLY delivered (callers call this only after the text
    or email went out: never for a draft, a failed send or a preview).
    Stamps who sent it and the Sequence B anchor (every send: B counts from
    the latest estimate). The stage moves for dashboard-owned leads only.
    Alias: mark_estimate_presented."""
    try:
        stamped = False
        if estimate_id and actor and actor not in ("system", "sms_worker"):
            from database import Estimate
            est = db.query(Estimate).filter(Estimate.id == estimate_id).first()
            if est is not None and not (est.sent_by or ""):
                est.sent_by = actor
                stamped = True
        if lead is not None:
            # The LATEST successful send is the anchor (Alan 2026-12-12, was
            # the first send): a lead re-quoted today starts Sequence B from
            # today's estimate (Shylah Craig: first estimate 12/9 while GHL
            # owned her, Olga's 12/11 send started B at follow-up 5).
            # A B run already going keeps its own anchor.
            lead.seq_b_anchor_at = _now()
            stamped = True
        if stamped and not is_dashboard_owned(lead):
            db.commit()
    except Exception as e:  # noqa: BLE001 - attribution never blocks the send
        logger.warning("estimate sent stamp failed for %s: %s", getattr(lead, "id", "?"), e)
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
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


mark_estimate_presented = mark_estimate_sent


def mark_campaign_completed(db, lead, *, family: str, actor: str = "followup_engine") -> bool:
    """The 365-day A/B campaign ended without a sale: Campaign Completed
    (GHL status abandoned, UNVERIFIED). No automatic restart."""
    if not is_dashboard_owned(lead) or (lead.sales_stage or "") not in ("info_needed", "estimate_sent"):
        return False
    return transition(db, lead, "campaign_completed", actor=actor, reason=f"sequence {family} completed")


def reopen_on_new_inquiry(db, lead, *, actor: str, evidence: str, authorized: bool = False) -> bool:
    """A terminal opportunity (lost, completed, or won with a NEW project)
    goes back to New Lead only on a verified new inquiry or an authorized
    decision. A duplicate submission never resets anything, an open lead is
    left alone, and an opted-out customer is never reopened into outreach
    (it goes to review instead)."""
    evidence = (evidence or "").strip()
    stage = lead.sales_stage or ""
    if stage not in TERMINAL:
        return False
    if not evidence or evidence.lower().startswith("duplicate"):
        return False
    if not authorized and evidence not in ("new_form_submission", "new_project_inquiry", "customer_called_new_project"):
        return False
    if getattr(lead, "do_not_contact", False):
        from services import sale_lifecycle as sl
        sl.review(db, "reopen_blocked_opt_out", f"reopen_dnc:{lead.id}:{evidence}", lead_id=lead.id,
                  detail={"evidence": evidence, "note": "New inquiry from an opted-out customer: needs re-consent."})
        db.commit()
        return False
    return transition(db, lead, "new_lead", actor=actor, reason=f"reopened: {evidence}", override=True)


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
    """Any money on record (Stripe, QuickBooks, hand-marked, sale ledger) or
    a live won sale. See sale_lifecycle.has_recorded_money."""
    from services import sale_lifecycle as sl
    return sl.has_recorded_money(db, lead) or sl.has_open_sale(db, lead)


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


def enroll_b_now(db, lead, now: datetime | None = None):
    """Start Sequence B for a dashboard lead whose estimate was just
    delivered. Same guards as enroll_due_b: never a second B, never a paid,
    do-not-contact or test lead, never when the follow-ups switch was off.
    Anchor = the LATEST delivery."""
    from database import FollowUpRun
    if lead is None or not is_dashboard_owned(lead) or (lead.sales_stage or "") != "estimate_sent":
        return None
    if getattr(lead, "do_not_contact", False) or getattr(lead, "is_test", False):
        return None
    if followups_off(db, lead):
        return None
    any_b = (db.query(FollowUpRun.id)
             .filter(FollowUpRun.lead_id == lead.id, FollowUpRun.family == "B",
                     FollowUpRun.test_mode.isnot(True))
             .first())
    if any_b is not None or _is_paid(db, lead):
        return None
    sent_at = (getattr(lead, "seq_b_anchor_at", "") or "") or _estimate_sent_at(db, lead) \
        or (lead.sales_stage_at or "") or _now()
    cls = 3 if _talked_60s(db, lead.id) else 2
    run = _engine_call("enroll", db, lead, "B", classification=cls, anchor_at=sent_at)
    if run is not None:
        audit(db, lead.id, actor="system", event="enroll_b", to_value=str(cls), reason=f"anchor {sent_at} (at send)")
    return run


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
        if _is_paid(db, lead) or followups_off(db, lead):
            continue
        # B's anchor is the LATEST successful presentation (a re-quote
        # before day 0 ended restarts day 0).
        sent_at = (getattr(lead, "seq_b_anchor_at", "") or "") or _estimate_sent_at(db, lead) \
            or (lead.sales_stage_at or "")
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
