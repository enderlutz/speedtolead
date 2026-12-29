"""Sales board API (sprint 2026-12-01, WS-BE3; Phase 2A/2B 2026-12-02).

GET  /api/sales-board                 six columns, counts, money, cards
POST /api/leads/{lead_id}/sales-stage {to, reason, override?}
Phase 2A sale lifecycle (services/sale_lifecycle.py):
POST /api/leads/{lead_id}/won-override      {reason, job_value, payment_info?, closed_by?}  owner-only (config)
POST /api/leads/{lead_id}/offline-payment   {method, amount, kind?, reference?, job_value?, closed_by?}
POST /api/sale-payments/verify              {payment_key}
POST /api/sale-payments/resolve             {payment_key, action, same_as?}
GET  /api/leads/{lead_id}/sales             sales, money measures, customer lifetime
POST /api/sales/{sale_id}/change-orders     {amount, reason, kind?}
POST /api/sales/{sale_id}/cancel            {reason}  owner-only (config)
GET  /api/payment-review                    open review items

Only leads with a sales_stage are on the board; a lead whose sales_stage is
blank is read-only here. WON is reached through a payment
(after_pay_hooks.on_paid); the manual endpoint allows it only as an admin
override.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

import clock
from api.auth import require_staff
from database import get_db, Lead, Estimate, FollowUpRun
from services import sales_stage as ss
from services import pipeline_stages as ps
from services import sale_lifecycle as sl

router = APIRouter()
logger = logging.getLogger(__name__)

CARD_LIMIT = 50


def _brand_of(lead) -> str:
    if (lead.division or "") == "brick":
        return "brick"
    if (lead.pipeline_version or "") == "v2b":
        return "sterling_b"
    return "sterling"


def _days_in_stage(at: str, now: datetime) -> int | None:
    dt = clock.parse_iso(at)
    if dt is None:
        return None
    return max(0, (now - dt).days)


def _signatures(db, lead_ids: list[str]) -> dict[str, float]:
    """lead id -> Signature price of its newest sent estimate (else newest)."""
    out: dict[str, tuple] = {}
    for i in range(0, len(lead_ids), 500):
        chunk = lead_ids[i:i + 500]
        for e in db.query(Estimate).filter(Estimate.lead_id.in_(chunk)).all():
            try:
                tiers = json.loads(e.tiers) if isinstance(e.tiers, str) else (e.tiers or {})
                sig = float((tiers or {}).get("signature") or 0)
            except (ValueError, TypeError):
                sig = 0.0
            if sig <= 0:
                continue
            key = (e.status in ("sent", "closed"), e.sent_at or "", e.created_at or "")
            if e.lead_id not in out or key > out[e.lead_id][0]:
                out[e.lead_id] = (key, sig)
    vals = {k: v[1] for k, v in out.items()}
    vals.update({k: v for k, (v, _pkg) in _package_values(db, lead_ids).items()})
    vals.update(_sold_values(db, lead_ids))
    for lid, v in _paid_in_full_values(db, [i for i in lead_ids if not vals.get(i)]).items():
        vals[lid] = v
    vals.update(_won_values(db, lead_ids))
    return vals


def _won_values(db, lead_ids: list[str]) -> dict[str, float]:
    """lead id -> the stored won value (Alan 2026-12-14): the agreed price of a
    paid job moved in from GHL, the same number as its GHL Closed Won card.
    Wins over the estimate's Signature price, which is not what they paid."""
    out: dict[str, float] = {}
    for i in range(0, len(lead_ids), 500):
        for lid, v in (db.query(Lead.id, Lead.won_value)
                       .filter(Lead.id.in_(lead_ids[i:i + 500]), Lead.won_value > 0)
                       .all()):
            out[lid] = float(v)
    return out


def _paid_in_full_values(db, lead_ids: list[str]) -> dict[str, float]:
    """lead id -> money actually received, for a lead with no estimate or sale
    of its own whose balance is paid (Alan 2026-12-14, Teila: a job
    set up in GHL had no value on the board). Only once the balance is in, so
    a lone $250 deposit never shows as the job's value."""
    from database import CustomerPayment
    rows = []
    for i in range(0, len(lead_ids), 500):
        rows += (db.query(CustomerPayment)
                 .filter(CustomerPayment.lead_id.in_(lead_ids[i:i + 500]),
                         CustomerPayment.kind.in_(("deposit", "balance", "extra")),
                         (CustomerPayment.status == "") | (CustomerPayment.status.is_(None)))
                 .all())
    cents: dict[str, int] = {}
    balance_paid: set[str] = set()
    for p in rows:
        net = (p.amount_cents or 0) - (p.refunded_cents or 0)
        cents[p.lead_id] = cents.get(p.lead_id, 0) + net
        if p.kind == "balance" and net > 0:
            balance_paid.add(p.lead_id)
    return {lid: round(c / 100, 2) for lid, c in cents.items() if lid in balance_paid and c > 0}


def _sold_values(db, lead_ids: list[str]) -> dict[str, float]:
    """lead id -> the sold job's deal value (final invoice total once billed,
    else booked + change orders), the same number GHL carries."""
    from database import Sale
    from services import sale_lifecycle as sl
    latest: dict[str, object] = {}
    for i in range(0, len(lead_ids), 500):
        for sale in db.query(Sale).filter(Sale.lead_id.in_(lead_ids[i:i + 500])).all():
            cur = latest.get(sale.lead_id)
            # a live sale wins over a cancelled one; then the newest project
            key = (sale.status != "cancelled", sale.project_seq or 0)
            if cur is None or key >= (cur.status != "cancelled", cur.project_seq or 0):
                latest[sale.lead_id] = sale
    out: dict[str, float] = {}
    for lid, s in latest.items():
        if s.status == "cancelled":
            # Alan 2026-12-13: the deposit isn't refundable and a cancelled job
            # stays Closed Won at what they actually paid, as it gets updated.
            cents = sl.financials(db, s)["net_collected_cents"]
        else:
            cents = sl.deal_value_cents(s)
        if cents > 0:
            out[lid] = round(cents / 100, 2)
    return out


def _package_values(db, lead_ids: list[str]) -> dict[str, tuple[float, str]]:
    """lead id -> (value, package) for leads whose customer told us on a call
    which package they want, when it isn't Signature (Alan 2026-12-10: the
    value follows their pick, the same number GHL gets)."""
    from database import CallIntent
    from services.sales_stage import presented_value
    said: set[str] = set()
    for i in range(0, len(lead_ids), 500):
        said |= {lid for (lid,) in db.query(CallIntent.lead_id)
                 .filter(CallIntent.lead_id.in_(lead_ids[i:i + 500]),
                         CallIntent.package_wanted.in_(("essential", "legacy"))).distinct().all()}
    out = {}
    for lid in said:
        value, pkg = presented_value(db, lid)
        if pkg != "signature" and value > 0:
            out[lid] = (value, pkg)
    return out


def _next_steps(db, lead_ids: list[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    if not lead_ids:
        return out
    runs = (db.query(FollowUpRun)
            .filter(FollowUpRun.lead_id.in_(lead_ids),
                    FollowUpRun.status.in_(("active", "deferred")),
                    FollowUpRun.test_mode.is_(False))
            .all())
    for r in runs:
        due = r.deferred_until if r.status == "deferred" and r.deferred_until else (r.next_due_at or "")
        cur = out.get(r.lead_id)
        if cur is None or (due and (not cur["due_at"] or due < cur["due_at"])):
            out[r.lead_id] = {"family": r.family or "", "step": r.current_step or 0,
                              "due_at": due, "status": r.status}
    return out


def _text_only(db, lead, anchor, opens) -> bool:
    try:
        from services import walkthrough
        return bool(walkthrough.no_call_reason(db, lead, anchor, opens))
    except Exception:  # noqa: BLE001 - the card still shows without it
        return False


@router.get("/sales-board")
def sales_board(owner: str = Query(""), brand: str = Query(""), full: str = "",
                user: dict = Depends(require_staff)):
    """full: stages (comma separated) to send every card for; the rest stop at
    CARD_LIMIT (the "Show more" button at the bottom of a column).
    owner: 'dashboard' | 'ghl' filters who follows the lead up; any other
    value filters the closer (deal_owner, else claimed_by). brand: sterling |
    sterling_b | brick."""
    db = get_db()
    try:
        now = clock.now_utc()
        q = db.query(Lead).filter(Lead.sales_stage.in_(ss.STAGES))
        q = q.filter((Lead.is_test.is_(False)) | (Lead.is_test.is_(None)))
        owner = (owner or "").strip()
        if owner in ("dashboard", "ghl"):
            q = q.filter(Lead.sales_owner == owner)
        elif owner:
            q = q.filter((Lead.deal_owner == owner) | ((Lead.deal_owner == "") & (Lead.claimed_by == owner)))
        leads = q.all()
        brand = (brand or "").strip().lower()
        if brand:
            leads = [l for l in leads if _brand_of(l) == brand]

        by_stage: dict[str, list] = {s: [] for s in ss.STAGES}
        for l in leads:
            by_stage[l.sales_stage].append(l)
        sigs = _signatures(db, [l.id for l in leads])

        from database import SalesAuditLog
        from services import auto_lost
        closed_ids = [l.id for l in by_stage.get("closed", [])]
        auto_ids: set[str] = set()
        loss_info: dict[str, dict] = {}          # newest evidence row per closed lead (badges for the pills)
        for i in range(0, len(closed_ids), 500):
            for lid, event, why, at in (db.query(SalesAuditLog.lead_id, SalesAuditLog.event, SalesAuditLog.reason,
                                                 SalesAuditLog.at)
                                        .filter(SalesAuditLog.lead_id.in_(closed_ids[i:i + 500]),
                                                SalesAuditLog.event.in_(auto_lost.LOSS_EVENTS))
                                        .order_by(SalesAuditLog.at.asc()).all()):
                if event == "auto_lost":
                    auto_ids.add(lid)
                try:
                    info = json.loads(why or "{}")
                except ValueError:
                    info = {}
                loss_info[lid] = info if isinstance(info, dict) else {}

        full_stages = {s.strip() for s in (full or "").split(",") if s.strip()}
        columns = []
        for stage in ss.STAGES:
            rows = sorted(by_stage[stage], key=lambda l: l.sales_stage_at or "", reverse=True)
            shown = rows if stage in full_stages else rows[:CARD_LIMIT]
            steps = _next_steps(db, [l.id for l in shown])
            cards = [{
                "id": l.id,
                "name": l.contact_name or l.contact_phone or "",
                "address": l.address or "",
                "owner": l.deal_owner or l.claimed_by or "",
                "sales_owner": l.sales_owner or "ghl",
                "brand": _brand_of(l),
                "days_in_stage": _days_in_stage(l.sales_stage_at or "", now),
                "sales_stage_at": l.sales_stage_at or "",
                "closed_reason": (l.closed_reason or "") if stage == "closed" else "",
                # Closed lost on its own (Alan 2026-12-13): the reason in words + "Put back"
                "lost_words": auto_lost.REASON_WORDS.get(l.closed_reason or "", (l.closed_reason or "").replace("_", " ")) if stage == "closed" else "",
                "auto_lost": l.id in auto_ids,
                # Closed lost pills (Alan 2026-12-14): every saved reason, primary first; none saved = none shown
                "lost_badges": auto_lost.badge_labels(auto_lost.loss_keys(l, loss_info.get(l.id))) if stage == "closed" else [],
                "signature_value": round(sigs.get(l.id, 0.0), 2),
                "next_followup": steps.get(l.id),
            } for l in shown]
            columns.append({
                "stage": stage,
                "public_stage": ps.PUBLIC_STAGE_NAME.get(stage, stage),
                "ghl_status": ps.ghl_status_for(stage),
                "count": len(rows),
                "signature_total": round(sum(sigs.get(l.id, 0.0) for l in rows), 2),
                "cards": cards,
            })
        return {"columns": columns, "generated_at": datetime.now(timezone.utc).isoformat()}
    finally:
        db.close()


# ── Follow-up track (Alan, 2026-12-09) ────────────────────────────────────
# "1 through 27 at the top, and which customers are in which follow-up", so a
# VA sees the calls she owes today. Only customers really enrolled in
# Sequence B are on it (Alan, same day: "only people that are enrolled are
# supposed to be on the follow-up track"); nobody is placed by the calendar.
# Reads only.

HOT_FROM, HOT_TO = 5, 12            # where people usually close: extra calls
TRACK_CARD_LIMIT = 60


def _aware(value) -> datetime | None:
    dt = clock.parse_iso(str(value or ""))
    if dt is not None and dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


@router.get("/sales-board/followup-track")
def followup_track(user: dict = Depends(require_staff)):
    from sqlalchemy import func
    from database import CallRecording
    from services import sequence_b_blueprint as bp
    from services import contact_hours as hours
    from services import followup_guide
    from services import va_calls
    db = get_db()
    try:
        now = clock.now_utc()
        today = now.astimezone(clock.CENTRAL).date()
        slots = {s.number: s for s in bp.SLOTS}
        # The timed call (#2): 1 open hour of waiting, then 2 open hours to call.
        timed = {n for n, s in slots.items() if s.kind == "call_task" and not s.call_day and s.grace is not None}
        cols: dict[int, list] = {n: [] for n in slots}
        runs: dict[str, FollowUpRun] = {}
        for r in (db.query(FollowUpRun)
                  .filter(FollowUpRun.family == "B", FollowUpRun.status.in_(("active", "deferred")),
                          FollowUpRun.test_mode.isnot(True)).all()):
            if r.lead_id and r.lead_id not in runs:
                runs[r.lead_id] = r
        paid = sl.paid_lead_ids(db) if runs else set()
        ids = [i for i in runs if i not in paid]
        leads = []
        for i in range(0, len(ids), 500):
            leads += db.query(Lead).filter(Lead.id.in_(ids[i:i + 500])).all()
        # Newest call with each customer, so a VA sees who was already rung.
        last_call: dict[str, tuple] = {}
        lids = [l.id for l in leads]
        for i in range(0, len(lids), 500):
            for lead_id, at in (db.query(CallRecording.lead_id, func.max(CallRecording.created_at))
                                .filter(CallRecording.lead_id.in_(lids[i:i + 500]))
                                .group_by(CallRecording.lead_id).all()):
                if lead_id and at:
                    last_call[lead_id] = at

        # Each customer sits on the follow-up that comes NEXT, with a countdown to it
        # (Alan, 2026-12-13: "it should complete it, move to the next one, and put a
        # countdown timer"). A call day that's still going (today, nobody has called)
        # keeps them on that call until it's made.
        placed = []
        for l in leads:
            if l.is_test or l.do_not_contact or (l.closed_reason or ""):
                continue
            r = runs[l.id]
            pending = min(max((r.current_step or 0) + 1, 1), len(slots))      # engine position is slot - 1
            due = _aware(r.deferred_until if r.status == "deferred" and r.deferred_until else r.next_due_at)
            anchor = _aware(r.anchor_at) or _aware(r.started_at) or now
            cur, cur_due = pending, due
            prev = pending - 1
            if prev >= 1 and slots[prev].kind == "call_task":
                try:
                    call_at = bp.due_at(prev, anchor)
                except Exception:  # noqa: BLE001
                    call_at = None
                lc = _aware(last_call.get(l.id))
                if call_at is not None and not (lc and lc >= call_at):
                    if prev in timed:            # the timed call: until its backup text goes
                        still_on = now < bp.backup_text_at(prev, call_at)
                    else:                        # a call day: until the day ends
                        still_on = call_at.astimezone(clock.CENTRAL).date() == today
                    if still_on:
                        cur, cur_due = prev, call_at
            nxt = cur + 1 if cur < len(slots) else 0
            if nxt == pending and cur != pending:
                nxt_due = due
            else:
                try:
                    nxt_due = bp.due_at(nxt, anchor) if nxt else None
                except Exception:  # noqa: BLE001
                    nxt_due = None
            placed.append((l, anchor, cur, cur_due, nxt, nxt_due))

        pids = [p[0].id for p in placed]
        sigs = _signatures(db, pids)

        calls_today = {"lilly": 0, "alan": 0}
        hot = 0
        for l, anchor, cur, cur_due, nxt, nxt_due in placed:
            s = slots[cur]
            is_call = s.kind == "call_task"
            if is_call and cur_due is None:
                # the engine already made the task and moved on: time the call from the blueprint
                try:
                    cur_due = bp.due_at(cur, anchor)
                except Exception:  # noqa: BLE001
                    cur_due = None
            due_day = cur_due.astimezone(clock.CENTRAL).date() if cur_due else None
            lc = clock.parse_iso(str(last_call.get(l.id) or ""))
            if lc is not None and lc.tzinfo is None:
                lc = lc.replace(tzinfo=timezone.utc)
            called_since = bool(is_call and cur_due and lc and lc >= cur_due)
            call_today = bool(is_call and due_day == today)
            if call_today and not called_since:
                calls_today[s.assignee if s.assignee == "alan" else "lilly"] += 1
            # Timed call: waiting (the hour before the window) -> open (2 open
            # hours to call) -> text_due (nobody called; the backup text's turn).
            call_state, opens_iso, text_iso, text_label, left = "", "", "", "", 0
            if cur in timed and cur_due:
                text_at = bp.backup_text_at(cur, cur_due)
                opens_iso, text_iso = cur_due.isoformat(), text_at.isoformat()
                text_label = hours.describe(text_at)
                if called_since:
                    call_state = "called"
                elif _text_only(db, l, anchor, cur_due):
                    call_state = "text_only"            # they said not to call: only the text goes
                elif now < cur_due:
                    call_state, left = "waiting", int(hours.open_left(now, cur_due).total_seconds())
                elif now < text_at:
                    call_state, left = "open", int(hours.open_left(now, text_at).total_seconds())
                else:
                    call_state = "text_due"
            in_hot = HOT_FROM <= cur <= HOT_TO
            hot += 1 if in_hot else 0
            cols[cur].append({
                "id": l.id, "name": l.contact_name or l.contact_phone or "", "address": l.address or "",
                "day": max(0, (today - anchor.astimezone(clock.CENTRAL).date()).days),
                "estimate_sent_at": anchor.isoformat(),
                "signature_value": round(sigs.get(l.id, 0.0), 2),
                "on_since": hours.describe(cur_due) if cur_due else "",
                "call_today": call_today, "call_overdue": bool(is_call and due_day and due_day < today and not called_since),
                "called": called_since,
                "call_state": call_state, "call_opens_at": opens_iso, "call_opens_label": hours.describe(cur_due) if call_state else "",
                "text_at": text_iso, "text_at_label": text_label, "open_seconds_left": left,
                "last_call_at": lc.isoformat() if lc else "",
                "next": nxt, "next_due": hours.describe(nxt_due) if nxt_due else "",
                # When THIS follow-up goes: the card's countdown.
                "due_at": cur_due.isoformat() if cur_due else "",
                "due_label": hours.describe(cur_due) if cur_due else "",
                "_sort": cur_due.isoformat() if cur_due else "9999",
            })

        columns = []
        for n, s in slots.items():
            # closest to getting this follow-up on top, farthest at the bottom
            rows = sorted(cols[n], key=lambda c: c["_sort"])
            for c in rows:
                c.pop("_sort", None)
            columns.append({
                "number": n, "day": s.day, "purpose": s.purpose, "kind": s.kind,
                # A text or email step that also gets a call (#6, #9, #11), and
                # what every must-make call is for (Alan 2026-12-28).
                "call_too": n in va_calls.MUST and s.kind != "call_task",
                "call_purpose": va_calls.CALL_PURPOSE.get(n, ""),
                "who": ("Alan" if s.assignee == "alan" else "Lilly") if s.kind == "call_task" else "",
                "hot": HOT_FROM <= n <= HOT_TO,
                "count": len(rows),
                "calls_today": sum(1 for c in rows if c["call_today"] and not c["called"]),
                "cards": rows[:TRACK_CARD_LIMIT],
                # What happens on this follow-up, for the VAs (1-12 for now).
                "guide": followup_guide.guide(n, db),
            })
        return {
            "columns": columns,
            "total": len(placed),
            "calls_today": calls_today,
            "hot": {"from": HOT_FROM, "to": HOT_TO, "count": hot},
            "note": ("" if placed else
                     "Nobody is enrolled in Sequence B yet. Sequence B is not switched on, so this track is empty. "
                     "Customers show up here on their follow-up once they are enrolled."),
            "generated_at": now.isoformat(),
            "open_now": hours.is_open(now),
        }
    finally:
        db.close()


@router.get("/sales-board/followup-track/{lead_id}/preview")
def followup_track_preview(lead_id: str, n: int = Query(..., ge=1), user: dict = Depends(require_staff)):
    """The exact text (and picture) this customer gets on follow-up n, built the
    way the engine builds it at the send moment (Alan, 2026-12-13: "under each
    customer ... click on it and it shows the text message they'll be getting,
    with the photo"). Reads only; sends nothing. A finished job newer than today
    can still change which picture goes by the time it sends."""
    from services import sequence_b_blueprint as bp
    from services import sequence_b_live as live
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if lead is None:
            raise HTTPException(404, "No such customer")
        now = clock.now_utc()
        run = (db.query(FollowUpRun)
               .filter(FollowUpRun.lead_id == lead_id, FollowUpRun.family == "B",
                       FollowUpRun.status.in_(("active", "deferred"))).first())
        due = _aware(getattr(run, "next_due_at", None)) if run is not None else None
        at = due if due is not None and due > now else now
        facts = live.lead_facts(db, lead, now=at)
        m = facts.project_match or {}
        out = []
        for t in bp.preview(n, facts, live.offer_snapshot(db)):
            if t.send_kind not in ("sms", "mms", "email", "backup_sms"):
                continue
            photos = list(m.get("photos") or []) if t.variant.key in bp.GREAT_IDEA_KEYS else []
            out.append({"channel": t.send_kind, "version": t.variant.key, "text": t.rendered.text,
                        "photos": photos[:1], "blocked": t.blocked})
        return {"lead_id": lead_id, "n": n, "as_of": at.isoformat(), "messages": out}
    finally:
        db.close()


@router.get("/leads/{lead_id}/auto-lost")
def auto_lost_info(lead_id: str, user: dict = Depends(require_staff)):
    """The lead page's "moved to Closed lost on its own" note and its Put back."""
    from services import auto_lost
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(404, "Lead not found")
        return {"auto_lost": auto_lost.put_back_info(db, lead)}
    finally:
        db.close()


@router.post("/leads/{lead_id}/put-back")
def put_back_closed_lost(lead_id: str, user: dict = Depends(require_staff)):
    """Undo an automatic Closed lost: back to the stage it was on, follow-ups
    left paused for a person to resume (Alan 2026-12-13, 2026-12-14)."""
    from services import auto_lost
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(404, "Lead not found")
        actor = (user or {}).get("sub") or "staff"
        if not auto_lost.put_back(db, lead, actor=actor):
            raise HTTPException(409, "Only a customer the system moved to Closed lost on its own can be put back here, and never one who texted STOP or whose number can't get texts.")
        return {"id": lead.id, "sales_stage": lead.sales_stage}
    finally:
        db.close()


class SalesStageBody(BaseModel):
    to: str
    reason: str = ""
    override: bool = False
    # Phase 2A: a Won override needs the confirmed full job value.
    job_value: float | None = None
    payment_info: str = ""
    closed_by: str = ""


@router.post("/leads/{lead_id}/sales-stage")
def set_sales_stage(lead_id: str, body: SalesStageBody, user: dict = Depends(require_staff)):
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(404, "Lead not found")
        if not (lead.sales_stage or ""):
            raise HTTPException(409, "This lead is not on the sales board yet; its stage is read-only here.")
        to = ps.normalize_stage(body.to) or (body.to or "").strip()
        actor = (user or {}).get("sub") or ""
        if to == "won":
            # Phase 2A: Won is never a plain stage move. It is an authorized
            # override with a reason and the confirmed job value, recorded as
            # a sale (no fabricated payment). Permission is the configured
            # override list (default owner only), not "any admin".
            return _won_override(db, lead, actor, body.reason, body.job_value, body.payment_info, body.closed_by)
        is_admin = (user or {}).get("role") == "admin"
        if body.override and not is_admin:
            raise HTTPException(403, "Only an admin can override a sales stage.")
        if to == "closed" and not (body.reason or "").strip():
            raise HTTPException(400, "Closing a lead needs a reason.")
        ok, why = ss.can_transition(lead.sales_stage, to, override=bool(body.override and is_admin))
        if not ok:
            msg = {
                "won_only_via_payment": "Won comes from the payment. An admin can override.",
                "terminal": f"{lead.sales_stage} is final. An admin can override.",
                "same_stage": f"Already {to}.",
                "unknown_stage": f"Unknown stage '{to}'.",
            }.get(why, f"Can't move from {lead.sales_stage} to {to}.")
            raise HTTPException(409 if why != "unknown_stage" else 400, msg)
        actor = (user or {}).get("sub") or (user or {}).get("name") or "staff"
        moved = ss.transition(db, lead, to, actor=actor, reason=(body.reason or "").strip(),
                              override=bool(body.override and is_admin))
        if not moved:
            raise HTTPException(409, "Stage not changed.")
        return {"id": lead.id, "sales_stage": lead.sales_stage, "sales_stage_at": lead.sales_stage_at,
                "closed_reason": lead.closed_reason or ""}
    finally:
        db.close()


# ── Phase 2A: the sale lifecycle (2026-12-02) ────────────────────────────

def _cents(dollars) -> int:
    try:
        return int(round(float(dollars or 0) * 100))
    except (TypeError, ValueError):
        return 0


def _won_override(db, lead, actor: str, reason: str, job_value, payment_info: str = "", closed_by: str = ""):
    try:
        out = sl.record_override(db, lead, actor=actor, reason=reason or "", job_value_cents=_cents(job_value),
                                 payment_info=payment_info or "", closed_by=(closed_by or "").strip())
    except sl.NotAllowed as e:
        raise HTTPException(403, str(e)) from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    db.refresh(lead)
    return {"id": lead.id, "sales_stage": lead.sales_stage, "sales_stage_at": lead.sales_stage_at, **out}


class OverrideBody(BaseModel):
    reason: str
    job_value: float
    payment_info: str = ""
    closed_by: str = ""
    new_project: bool = False


@router.post("/leads/{lead_id}/won-override")
def won_override(lead_id: str, body: OverrideBody, user: dict = Depends(require_staff)):
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(404, "Lead not found")
        return _won_override(db, lead, (user or {}).get("sub") or "", body.reason, body.job_value,
                             body.payment_info, body.closed_by)
    finally:
        db.close()


class OfflinePaymentBody(BaseModel):
    method: str                      # zelle | cash | check | other
    amount: float
    kind: str = "deposit"            # deposit | full | balance | extra
    reference: str = ""              # check number / Zelle confirmation (dedupes a double tap)
    job_value: float | None = None
    closed_by: str = ""


@router.post("/leads/{lead_id}/offline-payment")
def offline_payment(lead_id: str, body: OfflinePaymentBody, user: dict = Depends(require_staff)):
    """Verified offline money (Zelle/cash/check). Only people on the
    offline_payment_verifiers list (default alanbonner, olga); anyone else
    gets 403 and nothing is written."""
    if (body.kind or "") not in sl.COLLECT_KINDS:
        raise HTTPException(400, f"kind must be one of {sl.COLLECT_KINDS}")
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(404, "Lead not found")
        try:
            return sl.record_offline_payment(db, lead, actor=(user or {}).get("sub") or "", method=body.method,
                                             amount_cents=_cents(body.amount), kind=body.kind,
                                             reference=body.reference,
                                             job_value_cents=_cents(body.job_value) or None,
                                             closed_by=(body.closed_by or "").strip())
        except sl.NotAllowed as e:
            raise HTTPException(403, str(e)) from e
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
    finally:
        db.close()


class PaymentKeyBody(BaseModel):
    payment_key: str
    action: str = ""
    same_as: str = ""


@router.post("/sale-payments/verify")
def verify_sale_payment(body: PaymentKeyBody, user: dict = Depends(require_staff)):
    db = get_db()
    try:
        try:
            return sl.verify_payment(db, body.payment_key, actor=(user or {}).get("sub") or "")
        except sl.NotAllowed as e:
            raise HTTPException(403, str(e)) from e
        except ValueError as e:
            raise HTTPException(404, str(e)) from e
    finally:
        db.close()


@router.post("/sale-payments/resolve")
def resolve_sale_payment(body: PaymentKeyBody, user: dict = Depends(require_staff)):
    db = get_db()
    try:
        try:
            return sl.resolve_ambiguous_payment(db, body.payment_key, action=body.action,
                                                actor=(user or {}).get("sub") or "", same_as=body.same_as)
        except sl.NotAllowed as e:
            raise HTTPException(403, str(e)) from e
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
    finally:
        db.close()


@router.get("/leads/{lead_id}/sales")
def lead_sales(lead_id: str, user: dict = Depends(require_staff)):
    db = get_db()
    try:
        sales = sl.lead_sales(db, lead_id, include_cancelled=True)
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        return {"sales": [sl.sale_dict(db, s) for s in sales], "lifetime": sl.customer_lifetime(db, [lead_id]),
                # Phase 2D: across every lead row that is the same customer.
                "customer_lifetime": sl.customer_lifetime_value(db, lead) if lead else None}
    finally:
        db.close()


class ChangeOrderBody(BaseModel):
    amount: float
    reason: str
    kind: str = "change_order"        # change_order | discount | credit


@router.post("/sales/{sale_id}/change-orders")
def add_change_order(sale_id: str, body: ChangeOrderBody, user: dict = Depends(require_staff)):
    if not (body.reason or "").strip():
        raise HTTPException(400, "Say what was sold or why.")
    db = get_db()
    try:
        # Discounts and credits lower what the customer owes: same people as
        # the Closed Won override list (sales_override_users). Change orders
        # (more work sold) stay open to all staff.
        if (body.kind or "change_order") in ("discount", "credit") and \
                not sl.can_override(db, (user or {}).get("sub") or ""):
            raise HTTPException(403, "Only the owner can give a discount or credit.")
        try:
            return sl.record_change_order(db, sale_id, _cents(body.amount), reason=body.reason,
                                          actor=(user or {}).get("sub") or "", kind=body.kind)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
    finally:
        db.close()


class CancelSaleBody(BaseModel):
    reason: str


@router.post("/sales/{sale_id}/cancel")
def cancel_sale(sale_id: str, body: CancelSaleBody, user: dict = Depends(require_staff)):
    db = get_db()
    try:
        try:
            return sl.cancel_sale(db, sale_id, actor=(user or {}).get("sub") or "", reason=body.reason)
        except sl.NotAllowed as e:
            raise HTTPException(403, str(e)) from e
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
    finally:
        db.close()


@router.get("/payment-review")
def payment_review(status: str = Query("open"), user: dict = Depends(require_staff)):
    from database import PaymentReviewItem
    db = get_db()
    try:
        rows = (db.query(PaymentReviewItem).filter(PaymentReviewItem.status == status)
                .order_by(PaymentReviewItem.created_at.desc()).limit(500).all())
        return {"items": [{"id": r.id, "kind": r.kind, "lead_id": r.lead_id, "sale_id": r.sale_id,
                           "payment_key": r.payment_key, "detail": json.loads(r.detail or "{}"),
                           "status": r.status, "created_at": r.created_at} for r in rows]}
    finally:
        db.close()
