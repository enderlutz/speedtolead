"""Estimate version history, pre-send quality checks and the correction
process (Phase 2D, 2026-12-02).

(a) Versions. snapshot() freezes an estimate (inputs, sides, sq ft, the three
    package prices, address, who, when, why) into estimate_versions. The
    existing save paths call snapshot_if_on() after their own commit, so
    their behaviour never changes; it records only when sales_flags
    `estimate_versions_on` is on, or the lead has an open
    estimate_correction task (a correction needs the new version on record).

(b) Quality checks. quality_checks() returns warnings before a send; they
    are shown, not enforced, unless `estimate_quality_block_on` is on (then
    an "error" level warning blocks Approve & Send until acknowledged).

(c) Corrections. open_correction() makes one pending "estimate_correction"
    task (staff marked "customer says the scope or measurement is wrong",
    note required; behind `estimate_corrections_on`). resolve_correction()
    finishes it only when a NEW version of the lead's estimate was saved
    after the task was opened.
"""
from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

# Tunables (constants on purpose: the owner tunes them in one place).
SQFT_MIN_PLAUSIBLE = 100.0          # under this a fence estimate is almost surely a typo
SQFT_MAX_PLAUSIBLE = 15000.0        # over this, check the footage before it goes out
SQFT_CHANGE_PCT = 25.0              # "area changed a lot" vs the previous version
TIERS = ("essential", "signature", "legacy")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _j(raw, default):
    if isinstance(raw, (dict, list)):
        return raw
    try:
        v = json.loads(raw or "")
        return v if v is not None else default
    except (TypeError, ValueError):
        return default


def _f(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


# ── (a) versions ─────────────────────────────────────────────────────────

def _facts(est) -> dict:
    inputs = _j(est.inputs, {})
    sides = inputs.get("fence_sides") or []
    if isinstance(sides, str):
        sides = [s.strip() for s in sides.split(",") if s.strip()]
    tiers = _j(est.tiers, {})
    return {
        "inputs": inputs,
        "sides": list(sides),
        "sqft": _f(inputs.get("_sqft")),
        "tiers": {t: _f(tiers.get(t)) for t in TIERS},
        "address": str(inputs.get("address") or "").strip(),
    }


def snapshot(db, est, *, actor: str = "", reason: str = "saved", note: str = "", commit: bool = True):
    """Append one version row for `est`. Returns it."""
    from sqlalchemy import func
    from database import EstimateVersion
    facts = _facts(est)
    n = (db.query(func.max(EstimateVersion.version_no))
         .filter(EstimateVersion.estimate_id == est.id).scalar()) or 0
    row = EstimateVersion(
        id=str(uuid.uuid4()), estimate_id=est.id, lead_id=est.lead_id, version_no=int(n) + 1,
        reason=(reason or "saved")[:40], actor=(actor or "")[:120], status_at_snapshot=est.status or "",
        inputs_json=json.dumps(facts["inputs"], default=str), sides_json=json.dumps(facts["sides"]),
        sqft=facts["sqft"], tiers_json=json.dumps(facts["tiers"]), estimate_low=_f(est.estimate_low),
        estimate_high=_f(est.estimate_high), address=facts["address"][:300], note=(note or "")[:500],
        created_at=_now())
    db.add(row)
    db.flush()
    if commit:
        db.commit()
    return row


def recording_on(db, lead_id: str) -> bool:
    from services import sales_flags
    if sales_flags.is_on(db, sales_flags.ESTIMATE_VERSIONS):
        return True
    from services import sales_tasks
    return sales_tasks.pending_task(db, lead_id, "estimate_correction") is not None


def snapshot_if_on(db, est, *, actor: str = "", reason: str = "saved") -> None:
    """The hook the existing save/send paths call after their own commit.
    Never raises and never touches the estimate itself."""
    try:
        if est is None or not recording_on(db, est.lead_id):
            return
        snapshot(db, est, actor=actor, reason=reason, commit=True)
    except Exception as e:  # noqa: BLE001 - history must never break a save or a send
        logger.warning(f"estimate version snapshot failed for {getattr(est, 'id', '?')}: {e}")
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass


def versions(db, estimate_id: str = "", lead_id: str = "") -> list[dict]:
    from database import EstimateVersion
    q = db.query(EstimateVersion)
    if estimate_id:
        q = q.filter(EstimateVersion.estimate_id == estimate_id)
    if lead_id:
        q = q.filter(EstimateVersion.lead_id == lead_id)
    return [{"id": v.id, "estimate_id": v.estimate_id, "lead_id": v.lead_id, "version_no": v.version_no,
             "reason": v.reason, "actor": v.actor, "status": v.status_at_snapshot,
             "sides": _j(v.sides_json, []), "sqft": v.sqft, "tiers": _j(v.tiers_json, {}),
             "estimate_low": v.estimate_low, "estimate_high": v.estimate_high, "address": v.address,
             "note": v.note, "created_at": v.created_at}
            for v in q.order_by(EstimateVersion.created_at.asc()).all()]


# ── (b) quality checks ───────────────────────────────────────────────────

def _norm_addr(a: str) -> str:
    a = (a or "").lower()
    a = re.sub(r"[^a-z0-9 ]", " ", a)
    a = re.sub(r"\b(street|st|drive|dr|lane|ln|road|rd|court|ct|circle|cir|avenue|ave|boulevard|blvd|"
               r"way|trail|trl|place|pl|tx|texas|usa)\b", " ", a)
    return " ".join(a.split())


def _previous(db, est, cur: dict):
    """The newest earlier version of this lead's estimate(s) whose footage
    or prices differ from what's on the estimate now. None when there is
    nothing earlier to compare to."""
    from database import EstimateVersion
    rows = (db.query(EstimateVersion).filter(EstimateVersion.lead_id == est.lead_id)
            .order_by(EstimateVersion.created_at.desc()).all())
    for v in rows:
        tiers = _j(v.tiers_json, {})
        if abs(_f(v.sqft) - cur["sqft"]) > 0.5 or any(abs(_f(tiers.get(t)) - cur["tiers"][t]) > 0.5 for t in TIERS):
            return {"sqft": _f(v.sqft), "tiers": {t: _f(tiers.get(t)) for t in TIERS},
                    "version_no": v.version_no, "estimate_id": v.estimate_id}
    return None


def _w(code: str, level: str, message: str, **detail) -> dict:
    return {"code": code, "level": level, "message": message, **({"detail": detail} if detail else {})}


def quality_checks(db, est, lead=None) -> list[dict]:
    """Warnings for a person to read before the estimate goes out. Level
    'error' = almost surely wrong; 'warn' = look twice. Read-only."""
    from database import Lead, Proposal
    if lead is None:
        lead = db.query(Lead).filter(Lead.id == est.lead_id).first()
    cur = _facts(est)
    out: list[dict] = []
    sqft = cur["sqft"]
    if sqft <= 0:
        out.append(_w("zero_sqft", "error", "No square footage on this estimate."))
    elif sqft < SQFT_MIN_PLAUSIBLE or sqft > SQFT_MAX_PLAUSIBLE:
        out.append(_w("implausible_sqft", "warn", f"{sqft:,.0f} sq ft looks off for a fence. Check the footage.",
                      sqft=sqft))
    if not cur["sides"]:
        out.append(_w("missing_sides", "warn", "No fence sides picked."))

    t = cur["tiers"]
    priced = [(k, t[k]) for k in TIERS if t[k] > 0]
    if not priced:
        out.append(_w("no_prices", "error", "No package prices on this estimate."))
    elif [p for _, p in priced] != sorted(p for _, p in priced):
        out.append(_w("packages_out_of_order", "error",
                      "Package prices are out of order (Essential should be lowest, Legacy highest).",
                      tiers=t))

    prev = _previous(db, est, cur)
    if prev is not None and prev["sqft"] > 0 and sqft > 0:
        d_area = sqft - prev["sqft"]
        d_price = t["signature"] - prev["tiers"]["signature"]
        pct = abs(d_area) / prev["sqft"] * 100
        opposite = d_price != 0 and (d_area > 0) != (d_price > 0) and d_area != 0
        if pct > SQFT_CHANGE_PCT and opposite:
            out.append(_w("area_price_opposite", "warn",
                          f"Footage {'went up' if d_area > 0 else 'went down'} {pct:.0f}% since version "
                          f"{prev['version_no']} but the Signature price moved the other way.",
                          previous_sqft=prev["sqft"], sqft=sqft, previous_signature=prev["tiers"]["signature"],
                          signature=t["signature"]))
        elif d_area < 0 and d_price > 0:
            out.append(_w("price_up_area_down", "warn",
                          f"The price went up while the footage went down (version {prev['version_no']}: "
                          f"{prev['sqft']:,.0f} sq ft).", previous_sqft=prev["sqft"], sqft=sqft))

    if lead is not None:
        est_addr, lead_addr = _norm_addr(cur["address"]), _norm_addr(lead.address or "")
        if est_addr and lead_addr and est_addr != lead_addr and est_addr not in lead_addr and lead_addr not in est_addr:
            out.append(_w("address_mismatch", "warn", "The estimate's address doesn't match the lead's address."))
        try:
            from services.contact_restrictions import channel_status
            cs = channel_status(db, lead)
            if not cs["sms"]["allowed"] and not cs["email"]["allowed"]:
                why = cs["sms"]["words"] or cs["email"]["words"]
                out.append(_w("no_contact_channel", "error",
                              f"No way to send it to the customer: {why or 'no phone or email'}."))
        except Exception as e:  # noqa: BLE001
            logger.warning(f"quality check: channel status failed for {lead.id}: {e}")

    if (est.status or "") == "sent":
        has_link = db.query(Proposal.id).filter(Proposal.estimate_id == est.id).first() is not None
        if not has_link:
            out.append(_w("estimate_link_missing", "error", "Marked sent but there is no estimate link on record."))
    return out


def blocking(db, warnings: list[dict]) -> list[dict]:
    """The warnings that stop a send: only with estimate_quality_block_on,
    and only 'error' level ones."""
    from services import sales_flags
    if not sales_flags.is_on(db, sales_flags.ESTIMATE_QUALITY_BLOCK):
        return []
    return [w for w in warnings if w.get("level") == "error"]


# ── (c) corrections ──────────────────────────────────────────────────────

class CorrectionError(ValueError):
    pass


def open_correction(db, lead, *, actor: str, note: str, estimate_id: str = "", commit: bool = True):
    """Staff: 'customer says the scope or measurement is wrong'. One pending
    task per lead (a second call adds the note to it). Note required."""
    note = (note or "").strip()
    if not note:
        raise CorrectionError("Say what the customer says is wrong.")
    from services import sales_tasks
    existing = sales_tasks.pending_task(db, lead.id, "estimate_correction")
    if existing is not None:
        existing.note = f"{existing.note or ''}\n{note}".strip()
        task = existing
    else:
        assignee = (lead.deal_owner or lead.claimed_by or actor or "")
        task = sales_tasks.create_task(db, lead.id, "estimate_correction", assigned_to=assignee,
                                       note=(f"[estimate {estimate_id}] " if estimate_id else "") + note,
                                       created_by=actor or "staff")
        task.action_type = "other"
    from services.sales_stage import audit
    audit(db, lead.id, actor=actor, event="estimate_correction_opened", to_value=task.id, reason=note[:300])
    db.flush()
    if commit:
        db.commit()
    return task


def new_version_since(db, lead_id: str, since_iso: str):
    from database import EstimateVersion
    return (db.query(EstimateVersion)
            .filter(EstimateVersion.lead_id == lead_id, EstimateVersion.created_at > (since_iso or ""),
                    EstimateVersion.reason != "sent")
            .order_by(EstimateVersion.created_at.desc()).first())


def resolve_correction(db, task, *, actor: str, note: str = "", commit: bool = True):
    """Finish the correction task. Refused (CorrectionError) until a new
    estimate version (a save or an edit, not just a re-send) exists after
    the task was opened."""
    from services import sales_tasks
    if task is None or task.kind != "estimate_correction":
        raise CorrectionError("Not an estimate correction task")
    if task.status != "pending":
        raise CorrectionError("This correction is already finished")
    v = new_version_since(db, task.lead_id, task.created_at or "")
    if v is None:
        raise CorrectionError("Fix the estimate first: save a new version, then mark the correction done.")
    if note:
        task.note = f"{task.note or ''}\n{note}".strip()
    sales_tasks.finish_task(db, task, outcome=f"corrected:v{v.version_no}:{v.estimate_id}")
    if not task.assigned_to:
        task.assigned_to = actor or ""
    from services.sales_stage import audit
    audit(db, task.lead_id, actor=actor, event="estimate_correction_resolved", to_value=v.id,
          reason=f"version {v.version_no}")
    if commit:
        db.commit()
    return v
