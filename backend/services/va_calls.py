"""The follow-up rep's calls (2026-12-28).

Every call here is tied to ONE follow-up that really went out. There is no
timer, no daily quota and no re-calling: no follow-up, no call.

  must call    #2 and #12 (the sequence's own call steps), and #6, #9, #11
               once their text or email was sent
  good to call the other live follow-ups, #3 to #10
  #1           never: #2 is the call for that hour

The 27 steps, their timing and their words are untouched. This only reads what
the engine wrote down (followup_events). "Sent" means GoHighLevel took the
message. It is not proof of delivery; a later "failed" cancels the call.

How a call ends is read from the phone system, never typed in:
  open -> (Call button) -> checking -> done: answered | voicemail | no_answer
                                    -> review: the phone system can't say
A button press alone never counts. A failed or canceled dial leaves it open.

One call covers every follow-up sent before it. A new follow-up replaces an
older good-to-call one, so an ignored list never turns into a burst.
Nothing here texts or emails anybody.
"""
from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import IntegrityError

from clock import CENTRAL, now_utc, parse_iso

logger = logging.getLogger(__name__)

FROM_KEY = "va_calls_from"                 # set the first minute the switch is on: nothing older counts
CALL_STEPS = (2, 12)                       # the engine makes these itself
MUST = (2, 6, 9, 11, 12)
# Why each must-make call happens, in Alan's words (2026-12-28). The Follow-up
# track shows it next to the step, so a text or email step that also needs a
# call (#6, #9, #11) says so on screen.
CALL_PURPOSE = {
    2: "Check that they received the estimate.",
    6: "Ask if they watched the process video and if they have any questions about it.",
    9: "Ask if they saw the free stain samples message.",
    11: "Ask if they received the email from the owner.",
    12: "Check where they stand on their fence project.",
}
LATE = timedelta(hours=24)                 # the engine calls a step missed after the same 24 hours
MUST_LASTS, GOOD_LASTS = timedelta(days=4), timedelta(days=7)
DIAL_WAIT = timedelta(minutes=15)          # the button was pressed: how long we wait for the phone system
READ_WAIT = timedelta(minutes=30)          # a call with no recording or answer yet
AI_WAIT = timedelta(hours=2)
NEAR_PROMISE = timedelta(hours=24)         # a specialist is calling them: stay off the line
LIVE = ("open", "checking", "review")
OUTCOMES = {"answered": "Answered", "voicemail": "Voicemail", "no_answer": "No answer"}
NO_ANSWER = {"no-answer", "no_answer", "busy", "missed", "declined", "rejected"}
NOT_A_CALL = {"failed", "canceled", "cancelled"}
BANDS = (30, 90, 180, 365)

SAY = {
    2: "Hey {name}, this is {rep} with Sterling. I just wanted to make sure you got your estimate. Did you have any questions?",
    3: "Hey {name}, this is {rep} with Sterling. Did you get the message we sent with an idea for your fence?",
    4: "Hey {name}, this is {rep} with Sterling. Did you get the letter from Alan, our owner?",
    5: "Hey {name}, this is {rep} with Sterling. Did you get the customer review we sent over?",
    6: "Hey {name}, this is {rep} with Sterling. Did you get the video we sent over showing our fence staining process?",
    7: "Hey {name}, this is {rep} with Sterling. Did you get the text we sent about ways to pay?",
    8: "Hey {name}, this is {rep} with Sterling. Did you get the funny fence picture we sent?",
    9: "Hey {name}, did you get the message we sent about our stain samples?",
    10: "Hey {name}, this is {rep} with Sterling. Did you get the article we sent about protecting your fence?",
    11: "Hey {name}, this is {rep} with Sterling. Just checking if you received the email we sent over.",
    12: "Hey {name}, this is {rep} with Sterling. How have you been? Did you end up getting your fence taken care of?",
}
HAND_OFF = "Absolutely! Let me get one of our fence staining specialists on the line. They'll be able to answer that for you."
NOBODY_FREE = ("Absolutely! I'll have one of our fence staining specialists give you a call back so they can answer "
               "that for you.")

_WHO = r"(?:specialists?|project managers?|owner|alan|amy)"
_CALL_YOU = re.compile(rf"\b{_WHO}\b[^.?!]{{0,60}}\b(?:call you|give you a (?:quick )?call|reach out to you|call back)\b", re.I)
_ON_LINE = re.compile(rf"\b(?:{_WHO}\b[^.?!]{{0,40}}\bon the (?:line|phone)|transfer you|connect you (?:with|to))\b", re.I)


def _iso(d: datetime) -> str:
    return d.astimezone(timezone.utc).isoformat()


def is_on(db) -> bool:
    from services import sales_flags
    return sales_flags.is_on(db, sales_flags.VA_CALLS)


def started(db, now: datetime) -> datetime:
    """The cutover. Follow-ups sent before it never make a call."""
    from database import SystemConfig
    at = parse_iso(SystemConfig.get(db, FROM_KEY, "") or "")
    if at is None:
        SystemConfig.set(db, FROM_KEY, _iso(now))
        db.commit()
        at = now
    return at


# ── the phone system's side ──────────────────────────────────────────────

def note_attempt(db, lead_id: str, msg: dict) -> None:
    """Keep what GHL says about one call. Read on every pull, so "ringing"
    becomes "completed" later. Never breaks the pull."""
    from database import CallAttempt
    try:
        if not is_on(db):
            return
        meta = (msg.get("meta") or {}).get("call") or {}
        vals = dict(lead_id=lead_id, at=msg.get("dateAdded") or "", direction=(msg.get("direction") or "outbound").lower(),
                    status=str(meta.get("status") or msg.get("status") or "").strip().lower(),
                    seconds=int(meta.get("duration") or 0), ghl_user_id=str(msg.get("userId") or ""))
        row = db.query(CallAttempt).filter(CallAttempt.id == msg["id"]).first()
        if row is not None and all(getattr(row, k) == v for k, v in vals.items()):
            return
        with db.begin_nested():
            if row is None:
                row = CallAttempt(id=msg["id"])
                db.add(row)
            for k, v in vals.items():
                setattr(row, k, v)
            row.updated_at = _iso(now_utc())
            db.flush()
        db.commit()
    except Exception as e:  # noqa: BLE001 - a note about a call never costs us the call
        logger.warning("va calls: attempt note failed for %s: %s", lead_id, e)


class Dials:
    """Every outbound call to these customers since `since`, one per call id,
    from the phone log, the recordings and the message list together."""

    def __init__(self, db, lead_ids: set[str], since: datetime):
        from database import CallAttempt, CallRecording, Message, User
        self.of: dict[str, list[dict]] = defaultdict(list)
        if not lead_ids:
            return
        lo = _iso(since - timedelta(days=1))
        who = {u.ghl_user_id: u.username for u in db.query(User).filter(User.ghl_user_id != "").all() if u.ghl_user_id}
        got: dict[str, dict] = {}

        def put(key, lead_id, at, **kw):
            when = parse_iso(at)
            if when is None or when < since:
                return
            d = got.setdefault(key, {"id": key, "lead_id": lead_id, "at": when, "by": "", "status": "", "seconds": 0,
                                     "rec": None, "vm": False, "rec_state": ""})
            for k, v in kw.items():
                if v:
                    d[k] = v
        for m in db.query(Message.ghl_message_id, Message.lead_id, Message.created_at).filter(
                Message.lead_id.in_(lead_ids), Message.direction == "outbound", Message.message_type.like("%CALL%"),
                Message.created_at >= lo).all():
            if m[0]:
                put(m[0], m[1], m[2])
        for a in db.query(CallAttempt).filter(CallAttempt.lead_id.in_(lead_ids), CallAttempt.direction != "inbound",
                                              CallAttempt.at >= lo).all():
            put(a.id, a.lead_id, a.at, status=a.status, seconds=a.seconds, by=who.get(a.ghl_user_id, ""))
        for r in db.query(CallRecording.id, CallRecording.ghl_call_id, CallRecording.lead_id, CallRecording.created_at,
                          CallRecording.duration_seconds, CallRecording.is_voicemail, CallRecording.status,
                          CallRecording.recorded_by, CallRecording.call_direction).filter(
                CallRecording.lead_id.in_(lead_ids), CallRecording.created_at >= lo).all():
            if (r[8] or "").lower() != "inbound":
                put(r[1] or r[0], r[2], r[3], seconds=r[4], vm=bool(r[5]), rec=r[0], rec_state=r[6] or "",
                    by=who.get(r[7] or "", ""))
        for d in got.values():
            self.of[d["lead_id"]].append(d)
        for v in self.of.values():
            v.sort(key=lambda d: d["at"])


def judge(d: dict, now: datetime) -> str:
    """answered | voicemail | no_answer | checking | unknown | not_a_call.
    Never guessed from how long it rang."""
    if d["vm"] or d["status"] == "voicemail":
        return "voicemail"
    if d["rec"] and d["rec_state"] in ("transcribed", "analyzed"):
        return "answered"                                  # the transcript read it as a person, not a machine
    if d["status"] in NO_ANSWER:
        return "no_answer"
    if d["status"] in NOT_A_CALL:
        return "not_a_call"
    if d["rec_state"] != "failed" and now - d["at"] < READ_WAIT + timedelta(seconds=d["seconds"]):
        return "checking"
    return "unknown"


# ── making the calls, once per follow-up ─────────────────────────────────

def _sent_events(db, since: datetime):
    from database import FollowUpEvent, FollowUpRun
    return (db.query(FollowUpEvent, FollowUpRun).join(FollowUpRun, FollowUpRun.id == FollowUpEvent.run_id)
            .filter(FollowUpRun.family == "B", FollowUpRun.test_mode.isnot(True), FollowUpRun.mode == "live",
                    FollowUpEvent.created_at >= _iso(since),
                    ((FollowUpEvent.event_type == "step_sent") & (FollowUpEvent.outcome == "sent"))
                    | ((FollowUpEvent.event_type == "call_task_created") & (FollowUpEvent.outcome == "task_created"))
                    | ((FollowUpEvent.event_type == "call_backup_sent") & (FollowUpEvent.outcome == "sent"))
                    | (FollowUpEvent.event_type == "delivery_failed"))
            .order_by(FollowUpEvent.created_at, FollowUpEvent.id).all())


def _slots(db) -> dict[tuple[str, int], int]:
    from database import FollowUpSequence, FollowUpStep
    from services.followup_engine import _blueprint_ref
    out = {}
    for st in db.query(FollowUpStep).join(FollowUpSequence, FollowUpSequence.id == FollowUpStep.sequence_id).filter(
            FollowUpSequence.family == "B").all():
        ref = _blueprint_ref(st)
        if ref:
            out[(st.sequence_id, st.position)] = int(ref["slot"])
    return out


def plan(db, since: datetime) -> list[dict]:
    """The calls the follow-ups since `since` would make. Read-only: this is
    also the dry run."""
    from services import sequence_b_blueprint as bp
    slots, out, failed = _slots(db), {}, set()
    for ev, run in _sent_events(db, since):
        try:
            p = json.loads(ev.payload or "{}")
        except ValueError:
            continue
        pos = p.get("step_position")
        n = slots.get((run.sequence_id, pos)) if pos is not None else None
        if n is None:
            continue
        key, at = f"{run.id}:{n}", parse_iso(ev.created_at)
        if ev.event_type == "delivery_failed":
            failed.add(key)
            continue
        if at is None or n == 1 or n > 12 or ev.event_type == "call_backup_sent":
            continue                                       # the backup text stands in for a call; it isn't a new reason
        if (n in CALL_STEPS) != (ev.event_type == "call_task_created") or str(p.get("method") or "").endswith("unknown"):
            continue
        due = at
        late, ends = at + LATE, at + (MUST_LASTS if n in MUST else GOOD_LASTS)
        if n in CALL_STEPS:
            due = parse_iso(p.get("due_at") or "") or at
            text_at = bp.backup_text_at(n, due)
            late = bp.call_reminder_at(n, due) or (due + LATE)
            ends = text_at or (due + MUST_LASTS)
        out[key] = dict(id=key, run_id=run.id, lead_id=run.lead_id, slot=n, mandatory=n in MUST, event_id=ev.id,
                        task_id=str(p.get("task_id") or ""), touched_at=_iso(due), late_at=_iso(late), expires_at=_iso(ends))
    for key in failed:
        if key in out:
            out[key]["failed"] = True
    return list(out.values())


def _close(row, status: str, outcome: str, now: datetime) -> None:
    row.status, row.outcome, row.closed_at = status, outcome, _iso(now)


def sync(db, now: datetime | None = None) -> dict:
    """Every minute: new calls from new follow-ups, then where each open one
    stands. Safe to run twice, late, or in two workers at once. Commits."""
    from database import FollowUpRun, VaCall
    now = now or now_utc()
    out = {"made": 0, "closed": 0, "handed_over": 0}
    if not is_on(db):
        return out
    since = started(db, now)
    planned = plan(db, max(since, now - timedelta(days=9)))
    have = {r[0] for r in db.query(VaCall.id).filter(VaCall.id.in_([p["id"] for p in planned])).all()}
    failed = {p["id"] for p in planned if p.pop("failed", False)}
    for p in planned:
        if p["id"] in have or p["id"] in failed:
            continue
        try:
            with db.begin_nested():
                db.add(VaCall(**p, status="open", created_at=_iso(now)))
                db.flush()
            out["made"] += 1
        except IntegrityError:
            pass                                           # the other worker made it
    db.commit()

    rows = db.query(VaCall).filter(VaCall.status.in_(LIVE)).order_by(VaCall.touched_at, VaCall.slot).all()
    if rows:
        runs = {r.id: r for r in db.query(FollowUpRun).filter(FollowUpRun.id.in_({r.run_id for r in rows})).all()}
        dials = Dials(db, {r.lead_id for r in rows}, min(parse_iso(r.touched_at) for r in rows))
        by_lead = defaultdict(list)
        for r in rows:
            by_lead[r.lead_id].append(r)
        for lead_id, mine in by_lead.items():
            for r in mine:
                if r.id in failed:
                    _close(r, "canceled", "The follow-up didn't go through", now)
                elif runs.get(r.run_id) is None or runs[r.run_id].status == "stopped":
                    _close(r, "canceled", "Their follow-ups stopped", now)
            _reconcile([r for r in mine if r.status in LIVE], dials.of[lead_id], now)
            left = [r for r in mine if r.status == "open"]
            for r in left:
                newer = [x for x in mine if x.touched_at > r.touched_at and x.status in LIVE and (x.mandatory or not r.mandatory)]
                if newer:
                    _close(r, "superseded", "A newer follow-up went out", now)
                elif r.status == "open" and parse_iso(r.expires_at) <= now and not _just_dialed(r, now):
                    _close(r, "missed" if r.mandatory else "expired", "Nobody called in time", now)
            for r in mine:                                 # nobody could say: stop asking, count it as unknown
                if r.status == "review" and now - parse_iso(r.called_at) > timedelta(days=3):
                    _close(r, "done", "unknown", now)
            out["closed"] += sum(1 for r in mine if r.status not in LIVE)
            for r in mine:
                if r.status == "done" and r.task_id and r.outcome in ("answered", "voicemail"):
                    _finish_engine_task(db, r.task_id)
        db.commit()
    out["handed_over"] = read_calls(db, now)
    return out


def _just_dialed(r, now: datetime) -> bool:
    at = parse_iso(r.dialed_at)
    return at is not None and now - at < DIAL_WAIT


def _reconcile(rows: list, dials: list[dict], now: datetime) -> None:
    """One real call covers every follow-up sent before it. The newest
    must-call (else the newest) carries the result; the rest are covered."""
    rank = {"answered": 0, "voicemail": 1, "no_answer": 2, "checking": 3, "unknown": 4}
    waiting = [r for r in rows if r.status in LIVE]
    for r in waiting:
        real = [(rank[j], d["at"], j, d) for d in dials if d["at"] >= parse_iso(r.touched_at)
                and (j := judge(d, now)) != "not_a_call"]
        if not real:
            if r.status == "checking":
                r.status = "open"
            continue
        # A double dial (no answer, then again) is judged by its best try.
        first = min(x[1] for x in real)
        _, _, word, d = min((x for x in real if x[1] - first <= timedelta(minutes=10)), key=lambda x: (x[0], x[1]))
        r.dial_id, r.called_at, r.called_by = d["id"], _iso(d["at"]), d["by"] or r.dialed_by or ""
        if word == "checking" or (word in ("no_answer", "voicemail") and now - first < timedelta(minutes=10)):
            r.status = "checking"                          # a second try may still reach them
        elif word == "unknown":
            r.status = "review"
        else:
            _close(r, "done", word, now)
            r.ai_state = "waiting" if word == "answered" else ""
    done = [r for r in waiting if r.status == "done"]
    for dial_id in {r.dial_id for r in done}:
        same = sorted((r for r in done if r.dial_id == dial_id), key=lambda r: (r.mandatory, r.touched_at), reverse=True)
        for r in same[1:]:
            r.status, r.outcome, r.ai_state = "superseded", "Covered by the same call", ""


def _finish_engine_task(db, task_id: str) -> None:
    """#2 and #12: a call that reached a person or a voicemail closes the
    engine's task. A ring-out leaves it, so #2's backup text still goes."""
    from database import TaskFollowUp
    from services.sales_tasks import finish_task
    t = db.query(TaskFollowUp).filter(TaskFollowUp.id == task_id, TaskFollowUp.status == "pending").first()
    if t is not None:
        finish_task(db, t, "called")


# ── the list ─────────────────────────────────────────────────────────────

def _band(days: float) -> int:
    return next((i for i, b in enumerate(BANDS) if days <= b), len(BANDS))


def rank(row, anchor: datetime | None, now: datetime) -> tuple:
    """1 late must-call, 2 must-call, 3 good calls on #5 to #12, 4 the rest,
    newest estimates first. Must-calls: longest waiting first."""
    if row.mandatory:
        return (1 if parse_iso(row.late_at) < now else 2, 0, row.touched_at, row.id)
    newest = -parse_iso(row.touched_at).timestamp()
    if row.slot >= 5:
        return (3, 0, newest, row.id)
    return (4, _band((now - (anchor or now)).total_seconds() / 86400), newest, row.id)


def last_messages(db, run_ids: set[str]) -> dict[str, dict]:
    from database import FollowUpEvent
    out: dict[str, dict] = {}
    if run_ids:
        for ev in db.query(FollowUpEvent).filter(FollowUpEvent.run_id.in_(run_ids), FollowUpEvent.outcome == "sent",
                                                 FollowUpEvent.event_type.in_(("step_sent", "call_backup_sent"))
                                                 ).order_by(FollowUpEvent.created_at).all():
            p = json.loads(ev.payload or "{}")
            out[ev.run_id] = {"at": ev.created_at, "subject": p.get("subject") or "", "body": (p.get("body") or "")[:1200],
                              "channel": "email" if "email" in str(p.get("method") or "") else
                              "picture text" if p.get("pictures") else "text"}
    return out


def _held(db, leads: dict, dials: Dials, now: datetime) -> dict[str, str]:
    """Customers the rep leaves alone for now, and why. Their follow-ups keep
    going; an agreed call-back never takes them out of the sequence."""
    from database import TaskFollowUp
    from services import sales_callbacks as cb, sales_desk as desk
    ids, why = set(leads), {}
    for t in db.query(TaskFollowUp).filter(TaskFollowUp.lead_id.in_(ids), TaskFollowUp.status == "pending",
                                           TaskFollowUp.kind.in_((cb.KIND, "agreed_reconnect", "closer_handback"))).all():
        due = parse_iso(t.due_at)
        if t.kind == "closer_handback" or due is None or due <= now + NEAR_PROMISE:
            why[t.lead_id] = "A specialist is calling them"
    rec = desk.Record(db, now - desk.LOOKBACK, ids)
    for r in desk.older_callbacks(db, leads.values(), rec):
        if not r["handled"] and now - desk.OLD_PROMISE <= r["when"] <= now + NEAR_PROMISE:
            why[r["lead_id"]] = "A specialist is calling them"
    for lid in ids:
        if rec.unanswered(lid) is not None or rec.missed_call(lid, now - desk.MISSED_CALL_DAYS) is not None:
            why.setdefault(lid, "They're waiting on an answer from a specialist")
    return why


def queue(db, me: str, now: datetime | None = None) -> dict:
    """{"rows", "checking", "held", "counts", ...}. rows[0] is who to call next."""
    from database import Estimate, FollowUpRun, Lead, SalesWorkClaim, VaCall
    from services import sale_lifecycle as sl, sales_desk as desk, walkthrough
    from services.contact_restrictions import channel_status
    now = now or now_utc()
    calls = db.query(VaCall).filter(VaCall.status.in_(LIVE)).all()
    ids = {c.lead_id for c in calls}
    paid = sl.paid_lead_ids(db) if ids else set()
    leads = {l.id: l for l in db.query(Lead).filter(Lead.id.in_(ids)).all() if l.id not in paid and desk.sellable(l)}
    runs = {r.id: r for r in db.query(FollowUpRun).filter(FollowUpRun.id.in_({c.run_id for c in calls})).all()}
    today = datetime.combine(now.astimezone(CENTRAL).date(), datetime.min.time(), tzinfo=CENTRAL)
    dials, last = Dials(db, set(leads), today), last_messages(db, {c.run_id for c in calls})
    held = _held(db, leads, dials, now) if leads else {}
    claims = {c.lead_id: c for c in db.query(SalesWorkClaim).filter(SalesWorkClaim.expires_at > _iso(now)).all()}
    people, rep = desk.People(db, now), walkthrough.spoken_name(db, me) or "your name"
    quoted = {}
    for e in db.query(Estimate.lead_id, Estimate.sent_at).filter(Estimate.lead_id.in_(set(leads)), Estimate.sent_at != "",
                                                                 Estimate.sent_at.isnot(None)).order_by(Estimate.sent_at).all():
        quoted[e[0]] = e[1]
    best: dict[str, tuple] = {}
    checking, waiting = [], []
    for c in calls:
        lead, run = leads.get(c.lead_id), runs.get(c.run_id)
        if lead is None or run is None or run.status != "active":
            continue                                       # paid, stopped, paused, or they asked us to wait
        k = rank(c, parse_iso(run.anchor_at), now)
        row = {"id": c.id, "lead_id": lead.id, "name": lead.contact_name or "", "phone": lead.contact_phone or "",
               "address": lead.address or "", "ghl_contact_id": lead.ghl_contact_id or "",
               "ghl_location_id": lead.ghl_location_id or "", "slot": c.slot, "must": bool(c.mandatory), "tier": k[0],
               "late": bool(c.mandatory) and parse_iso(c.late_at) < now, "touched_at": c.touched_at, "due_at": c.late_at,
               "why": f"Follow-up {c.slot} " + ("call is due" if c.slot in CALL_STEPS else "went out"),
               "say": SAY[c.slot].format(name=desk_first(lead), rep=rep), "last": last.get(c.run_id),
               "quoted_at": quoted.get(lead.id, ""), "status": c.status, "called_at": c.called_at,
               "note": "You pressed Call, but no call has shown up" if c.dialed_at and not c.dial_id else "",
               "claimed_by": "", "claimed_by_name": "", "_k": k}
        cl = claims.get(lead.id)
        if cl is not None:
            row["claimed_by"], row["claimed_by_name"] = cl.username, people.name(cl.username)
        if c.status != "open" or _just_dialed(c, now):
            checking.append(row)
            continue
        if lead.id in held:
            waiting.append({**row, "note": held[lead.id]})
            continue
        if not c.mandatory and any(judge(d, now) != "not_a_call" for d in dials.of[lead.id]):
            waiting.append({**row, "note": "Already called today"})
            continue
        cs = channel_status(db, lead, now)["call"]
        if not cs["allowed"]:
            waiting.append({**row, "note": cs["words"] or "No calls"})
            continue
        if lead.id not in best or k < best[lead.id][0]:
            best[lead.id] = (k, row)
    rows = [r for _, r in sorted(best.values(), key=lambda x: x[0])]
    clean = lambda xs: [{k: v for k, v in x.items() if k != "_k"} for x in xs]  # noqa: E731
    from services import contact_hours, no_send_days
    return {"on": is_on(db), "rows": clean(rows), "checking": clean(sorted(checking, key=lambda r: r["called_at"], reverse=True)),
            "held": clean(waiting), "counts": {"must": sum(r["must"] for r in rows), "late": sum(r["late"] for r in rows),
                                               "good": sum(not r["must"] for r in rows), "all": len(rows)},
            "open_now": contact_hours.is_open(now) and not no_send_days.blocked(db, now),
            "hand_off": HAND_OFF, "nobody_free": NOBODY_FREE}


def desk_first(lead) -> str:
    return ((lead.contact_name or "").split() or ["there"])[0]


def start_call(db, call_id: str, me: str, now: datetime | None = None) -> dict:
    """The Call button: look at everything again, hold the customer, note the
    press. ValueError / Conflict carry the words for the screen."""
    from database import FollowUpRun, Lead, VaCall
    from services import contact_hours, eligibility, no_send_days, sales_callbacks as cb, sales_desk as desk
    now = now or now_utc()
    c = db.query(VaCall).filter(VaCall.id == call_id).first()
    if c is None:
        raise ValueError("That call isn't there any more")
    lead = db.query(Lead).filter(Lead.id == c.lead_id).first()
    run = db.query(FollowUpRun).filter(FollowUpRun.id == c.run_id).first()
    if not is_on(db) or c.status != "open" or lead is None or run is None or run.status != "active":
        raise cb.Conflict("This call isn't needed any more")
    if not contact_hours.is_open(now) or no_send_days.blocked(db, now):
        raise cb.Conflict("We're closed right now. Call when we open")
    ok, why = eligibility.can_send(db, lead, "call", now=now)
    if not ok:
        raise cb.Conflict(desk.why_not(db, lead) or "They asked us not to call right now")
    if (hold := _held(db, {lead.id: lead}, Dials(db, set(), now), now).get(lead.id)):
        raise cb.Conflict(hold)
    got, who = desk.claim(db, lead.id, me, now)
    if not got:
        raise cb.Conflict(f"{desk.People(db, now).name(who) or 'Somebody'} is already on it")
    db.refresh(c)
    if c.status != "open" or (_just_dialed(c, now) and c.dialed_by != me):
        desk.release(db, lead.id, me)
        raise cb.Conflict("Somebody just called them")
    c.dialed_at, c.dialed_by = _iso(now), me
    db.commit()
    from services import fast_sync
    fast_sync.want(lead.id, 90, again=True)                # go look for the call, instead of asking the rep
    return {"ok": True}


def settle(db, call_id: str, outcome: str, me: str, now: datetime | None = None) -> None:
    """Only for a call the phone system couldn't explain: a person says."""
    from database import VaCall
    from services import sales_callbacks as cb, sales_stage
    now = now or now_utc()
    c = db.query(VaCall).filter(VaCall.id == call_id).first()
    if c is None or c.status != "review":
        raise cb.Conflict("That one is already sorted out")
    if outcome not in OUTCOMES:
        raise ValueError("Pick how it ended")
    _close(c, "done", outcome, now)
    c.ai_state = "none" if outcome == "answered" else ""
    sales_stage.audit(db, c.lead_id, actor=me, event="va_call_settled", to_value=outcome, reason=c.id)
    db.commit()


# ── handing a customer to a specialist ───────────────────────────────────

def hand_over(db, lead, *, reason: str, actor: str, source: str, key: str, call_id: str = "") -> bool:
    """One urgent call-back per customer, in the shared specialist column. No
    time is promised unless the customer agreed to one. True when it's new.
    The caller commits."""
    from database import Estimate
    from services import sales_callbacks as cb, sales_tasks
    from database import SalesTaskEvent
    if db.query(SalesTaskEvent.id).filter(SalesTaskEvent.idempotency_key == key).first():
        return False                                       # this call already asked, even if it's been handled since
    open_ = sales_tasks.pending_task(db, lead.id, "closer_handback")
    est = (db.query(Estimate.id).filter(Estimate.lead_id == lead.id, Estimate.sent_at.isnot(None))
           .order_by(Estimate.sent_at.desc()).first())
    who = sales_tasks.pick_closer(db, prefer=lead.deal_owner or "")
    task = open_ or sales_tasks.create_task(db, lead.id, "closer_handback", assigned_to=who.username if who else "",
                                            due_at=_iso(now_utc()), note=reason[:300], created_by=actor or "system")
    cb.log(db, task, "also_asked" if open_ is not None else "created", actor=actor, key=key,
           detail={"reason": reason[:300], "source": source, "call_id": call_id, "estimate_id": est[0] if est else ""})
    return open_ is None


def tell(db, call_id: str, what: str, note: str, me: str, now: datetime | None = None) -> dict:
    """The rep's two optional buttons: "I transferred them" and "they need a
    call back" (so a failed transfer never waits on the AI)."""
    from database import Lead, VaCall
    from services import sales_desk as desk, sales_outcomes, sales_stage
    c = db.query(VaCall).filter(VaCall.id == call_id).first()
    if c is None:
        raise ValueError("That call isn't there any more")
    lead = db.query(Lead).filter(Lead.id == c.lead_id).first()
    if what not in ("transferred", "call_back"):
        raise ValueError("Pick one")
    if (why := desk.why_not(db, lead)):
        from services.sales_callbacks import Conflict
        raise Conflict(why)
    note = sales_outcomes._clean(note)[:300]
    new = False
    if what == "transferred":
        c.transfer = "rep_said_yes"
    else:
        c.transfer = "asked_callback"
        new = hand_over(db, lead, reason=note or "They asked something for a specialist", actor=me, source="rep",
                        key=f"va:{c.id}:rep", call_id=c.dial_id)
    sales_stage.audit(db, lead.id, actor=me, event="va_call_" + what, to_value=c.id, reason=note)
    db.commit()
    return {"ok": True, "new": new}


def engaged(intent, text: str) -> str:
    """Why a specialist should call, from the call's own reader and words.
    "" = nothing to hand over."""
    if _CALL_YOU.search(text or ""):
        return "We told them a specialist would call back"
    if _ON_LINE.search(text or ""):
        return "A transfer was tried. We can't tell if it went through"
    if intent is None:
        return ""
    line = (intent.one_line or intent.wanted or "").strip()
    if intent.callback_phrase and (intent.temperature or "") != "cold":
        return f'They said: "{intent.callback_phrase[:120]}"'
    if intent.temperature == "hot":
        return line or "They sound ready"
    if intent.temperature == "warm" and (intent.blocker or "") in ("price", "scope_unclear", "competitor", "waiting_on_us"):
        return line or f"They brought up {intent.blocker.replace('_', ' ')}"
    return ""


def read_calls(db, now: datetime) -> int:
    """Answered calls, once the AI has read them: anything for a specialist
    goes to the specialist column. No reading after two hours = say so."""
    from database import CallIntent, CallRecording, CallTranscript, Lead, VaCall
    from services import sales_desk as desk, sales_roles
    n, bosses = 0, sales_roles.specialist_names(db)
    for c in db.query(VaCall).filter(VaCall.status == "done", VaCall.ai_state == "waiting").all():
        rec = db.query(CallRecording.id).filter((CallRecording.ghl_call_id == c.dial_id) | (CallRecording.id == c.dial_id)).first()
        intent = db.query(CallIntent).filter(CallIntent.recording_id == rec[0]).first() if rec else None
        words = (db.query(CallTranscript.full_text).filter(CallTranscript.recording_id == rec[0]).scalar() or "") if rec else ""
        late = now - (parse_iso(c.called_at) or now) > AI_WAIT
        if intent is None and not late:
            continue
        c.ai_state = "read" if intent is not None else "none"
        lead = db.query(Lead).filter(Lead.id == c.lead_id).first()
        if (c.called_by or "").lower() in bosses or lead is None or desk.why_not(db, lead) or c.transfer == "rep_said_yes":
            continue
        why = engaged(intent, words)
        if why:
            n += hand_over(db, lead, reason=why, actor="system", source="ai", key=f"va:{c.id}:ai", call_id=c.dial_id)
    db.commit()
    return n


def close_handled(db, now: datetime | None = None) -> int:
    """An urgent call-back ends when a specialist really talked to them after
    it was made. A ring-out or a voicemail leaves it open."""
    from database import CallRecording, TaskFollowUp, User
    from services import sales_callbacks as cb, sales_desk as desk, sales_roles
    from services.sales_tasks import finish_task
    now, n = now or now_utc(), 0
    tasks = db.query(TaskFollowUp).filter(TaskFollowUp.kind == "closer_handback", TaskFollowUp.status == "pending").all()
    if not tasks:
        return 0
    bosses = sales_roles.specialist_names(db)
    who = {u.ghl_user_id: u.username for u in db.query(User).filter(User.ghl_user_id != "").all() if u.ghl_user_id}
    for t in tasks:
        for r in db.query(CallRecording).filter(CallRecording.lead_id == t.lead_id, CallRecording.created_at > t.created_at,
                                                CallRecording.is_voicemail.isnot(True),
                                                CallRecording.status.in_(("transcribed", "analyzed")),
                                                CallRecording.duration_seconds >= desk.REAL_TALK_SECONDS).all():
            by = who.get(r.recorded_by or "", "")
            if by.lower() in bosses:
                finish_task(db, t, "talked")
                cb.log(db, t, "completed", actor=by, detail={"outcome": "talked", "evidence": r.id}, key=f"{t.id}:talked")
                n += 1
                break
    db.commit()
    return n


def tick() -> dict:
    from database import get_db
    db = get_db()
    try:
        out = sync(db)
        if is_on(db):
            out["handled"] = close_handled(db)
        return out
    finally:
        db.close()
