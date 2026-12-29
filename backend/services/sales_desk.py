"""The VA work queue: one ranked list, one row per customer (2026-12-26).

Read-only except claim/release. It reuses what already exists: the on-call
clock, call-back tasks, Sequence B call tasks, Stella's and the VAs' older
call-backs, messages and call recordings.

Row types, and when each is late:
  callback      a promise. Due at its time; overdue until somebody ends it
  missed_call   they called and nobody picked up          15 staffed minutes
  reply         they wrote and no PERSON has answered     15 staffed minutes
  new_lead      nobody has called them yet                 5 staffed minutes
  urgent        the follow-up rep's customer asked something
                for a specialist (services/va_calls.py)    15 staffed minutes
  presentation  estimate sent, never walked through live  same day; 3 tries at
                                                          different times
  sequence      a follow-up call (#2, #12) is due         its own window
  missing_info  we can't price it yet                     same day

Ranking (tier, then who has waited past their deadline longest):
  1 a promise that is due now         never outranked by anything on this list
  2 a promise that is overdue
  3 missed calls, replies and new leads still inside their time, then late ones
  4 routine work that has waited more than AGED staffed hours (so it is never
    starved by a steady stream of fresh leads)
  5 presentation   6 sequence   7 missing info
A live ringing call isn't here: the phone rings. Answer it first.

"Staffed" = the On call schedule when that day has shifts, otherwise the
approved contact hours (weekdays 8-7:30, Saturday 10-6, Sunday 11-5).

Automated messages never count as an answer. The older action queue counts any
outbound message, so a follow-up text after a customer's question hid it.
"""
from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from sqlalchemy import case, func, text
from sqlalchemy.exc import IntegrityError

from clock import CENTRAL, now_utc, parse_iso

logger = logging.getLogger(__name__)

LEASE = timedelta(minutes=10)
AGED = timedelta(hours=8)
SLA_MINUTES = {"new_lead": 5, "missed_call": 15, "reply": 15, "urgent": 15}
LABEL = {"callback": "Promised call-back", "missed_call": "Missed call", "reply": "Waiting on our answer",
         "new_lead": "New lead", "urgent": "Needs a specialist", "presentation": "Walk through the estimate", "sequence": "Follow-up call",
         "missing_info": "Missing information"}
TYPES = tuple(LABEL)
ROUTINE_TIER = {"presentation": 5, "sequence": 6, "missing_info": 7}
LOOKBACK = timedelta(days=30)
MISSED_CALL_DAYS = timedelta(days=7)
NEW_LEAD_DAYS = timedelta(days=14)
# A call-back from before this queue (Stella's reminders mostly) older than this
# is listed under "Old call-backs to sort out", not ranked with today's work: the
# dry run found 146, half over a month old. A promise saved here never moves there.
OLD_PROMISE = timedelta(days=14)
PRESENT_TRIES = 3                      # the first try and up to two more
REAL_TALK_SECONDS = 60
OPEN_TO_TEAM_AFTER = timedelta(minutes=15)
FINISHED_STAGES = ("won", "closed", "campaign_completed")

# "Thanks!", "ok", a thumbs-up reaction: nothing to answer.
_ACK = re.compile(r"^\W*((ok(ay)?|k|thanks?( you)?( so much| very much)?|thank u|ty|got it|great|perfect|sounds good|cool|"
                  r"will do|you too)\W*)+$|^\W*(liked|loved|laughed at|emphasized) [\"“].*$", re.I | re.S)
# A text a person set in motion that answers them: the quote or booking link.
_REAL_LINK = re.compile(r"/(p|b|pay)/[A-Za-z0-9_-]{6,}")


def _iso(d: datetime) -> str:
    return d.astimezone(timezone.utc).isoformat()


# ── staffed time ─────────────────────────────────────────────────────────

class Staffed:
    """Minutes somebody is working, from the schedule or the contact hours."""

    def __init__(self, db, now: datetime):
        from database import OnCallShift
        from services import no_send_days
        self.days_off = no_send_days.is_on(db)
        lo = (now - LOOKBACK - timedelta(days=2)).astimezone(CENTRAL).date().isoformat()
        self.db, self.shifts, self._days = db, defaultdict(list), {}
        for s in db.query(OnCallShift).filter(OnCallShift.date >= lo).all():
            self.shifts[s.date].append((s.start_min or 0, s.end_min or 0))
        self.scheduled = bool(self.shifts.get(now.astimezone(CENTRAL).date().isoformat()))

    def day(self, d) -> list[tuple[datetime, datetime]]:
        if d in self._days:
            return self._days[d]
        from services import contact_hours, no_send_days
        noon = datetime(d.year, d.month, d.day, 12, tzinfo=CENTRAL)
        out: list[tuple[datetime, datetime]] = []
        rows = sorted(self.shifts.get(d.isoformat(), []))
        if rows:
            for a, b in rows:
                s = datetime(d.year, d.month, d.day, tzinfo=CENTRAL).replace(hour=min(a // 60, 23), minute=a % 60)
                e = datetime(d.year, d.month, d.day, tzinfo=CENTRAL).replace(hour=min(b // 60, 23),
                                                                             minute=59 if b >= 1440 else b % 60)
                if out and s <= out[-1][1]:
                    out[-1] = (out[-1][0], max(out[-1][1], e))
                elif e > s:
                    out.append((s, e))
        elif not (self.days_off and no_send_days.name_of(self.db, noon)):
            out = [contact_hours.window(noon)]
        self._days[d] = out
        return out

    def add(self, start: datetime, amount: timedelta) -> datetime:
        """`start` plus `amount` of staffed time."""
        d, left = start.astimezone(CENTRAL).date(), amount
        for _ in range(60):
            for a, b in self.day(d):
                lo = max(a, start)
                if lo >= b:
                    continue
                if b - lo >= left:
                    return (lo + left).astimezone(timezone.utc)
                left -= b - lo
            d += timedelta(days=1)
        return start + amount

    def between(self, a: datetime, b: datetime) -> timedelta:
        total, d, end = timedelta(0), a.astimezone(CENTRAL).date(), b.astimezone(CENTRAL).date()
        while d <= end:
            for s, e in self.day(d):
                lo, hi = max(s, a), min(e, b)
                if hi > lo:
                    total += hi - lo
            d += timedelta(days=1)
        return total

    def open_at(self, when: datetime) -> bool:
        return any(a <= when < b for a, b in self.day(when.astimezone(CENTRAL).date()))


# ── what happened with each customer ─────────────────────────────────────

class Record:
    """Calls and messages per customer since `since`, in a few bulk queries."""

    def __init__(self, db, since: datetime, lead_ids: set[str] | None = None):
        from database import CallRecording, FollowUpEvent, Message
        from services.followup_status import automated_template_keys, template_key
        from services.thread_intent import is_chat
        lo = _iso(since)
        self.calls_out: dict[str, list[datetime]] = defaultdict(list)
        self.talks: dict[str, list[datetime]] = defaultdict(list)
        self.calls_in: dict[str, list[datetime]] = defaultdict(list)
        self.person_out: dict[str, list[datetime]] = defaultdict(list)
        self.inbound: dict[str, list[tuple[datetime, str, str]]] = defaultdict(list)
        self.last: dict[str, tuple[datetime, str]] = {}

        auto_ids: set[str] = set()
        auto_mail: list[datetime] = []
        for payload, at in (db.query(FollowUpEvent.payload, FollowUpEvent.created_at)
                            .filter(FollowUpEvent.outcome == "sent", FollowUpEvent.created_at >= lo).all()):
            try:
                p = json.loads(payload or "{}")
            except ValueError:
                continue
            if p.get("ghl_message_id"):
                auto_ids.add(p["ghl_message_id"])
            elif parse_iso(at):
                auto_mail.append(parse_iso(at))
        try:
            keys = automated_template_keys(db)
        except Exception as e:  # noqa: BLE001 - the ids above still catch our own sequence
            logger.warning("sales desk: template keys failed: %s", e)
            keys = frozenset()

        def seen(lid, at, words):
            if lid not in self.last or at > self.last[lid][0]:
                self.last[lid] = (at, words)

        q = db.query(CallRecording.lead_id, CallRecording.created_at, CallRecording.call_direction,
                     CallRecording.is_voicemail, CallRecording.duration_seconds) \
            .filter(CallRecording.lead_id.isnot(None), CallRecording.created_at >= lo)
        few = lead_ids is not None and len(lead_ids) <= 50
        if few:
            q = q.filter(CallRecording.lead_id.in_(lead_ids))
        for lid, at, way, vm, secs in q.all():
            when = parse_iso(at)
            if when is None or (lead_ids is not None and lid not in lead_ids):
                continue
            real = not vm and (secs or 0) >= REAL_TALK_SECONDS
            if real:
                self.talks[lid].append(when)
            if (way or "").lower() == "outbound":
                self.calls_out[lid].append(when)
                seen(lid, when, "We talked" if real else "We called, no answer")
            elif not vm and (secs or 0) >= 15:
                self.calls_in[lid].append(when)         # somebody picked up
                seen(lid, when, "They called and we talked")
        self.rang_in: dict[str, list[datetime]] = defaultdict(list)
        q = db.query(Message.lead_id, Message.direction, Message.body, Message.message_type, Message.created_at,
                     Message.ghl_message_id) \
            .filter(Message.lead_id.isnot(None), Message.lead_id != "", Message.created_at >= lo)
        if few:
            q = q.filter(Message.lead_id.in_(lead_ids))
        for lid, way, body, typ, at, mid in q.all():
            when = parse_iso(at)
            if when is None or (lead_ids is not None and lid not in lead_ids):
                continue
            t = (typ or "").upper()
            if "CALL" in t:
                if way == "inbound":
                    self.rang_in[lid].append(when)
                elif not any(abs(when - c) < timedelta(minutes=2) for c in self.calls_out[lid]):
                    self.calls_out[lid].append(when)    # the call has no recording
                    seen(lid, when, "We called, no answer")
                continue
            if not is_chat(typ):
                continue
            words = " ".join((body or "").split())
            if way == "inbound":
                if words:
                    self.inbound[lid].append((when, words, "email" if "EMAIL" in t else "sms"))
                    seen(lid, when, f"They wrote: {words[:80]}")
                continue
            auto = (mid in auto_ids or (template_key(body) in keys and not _REAL_LINK.search(body or ""))
                    or ("EMAIL" in t and any(abs(when - a) < timedelta(minutes=3) for a in auto_mail)))
            if not auto:
                self.person_out[lid].append(when)
            seen(lid, when, "Automatic message" if auto else f"We wrote: {words[:80]}")

    def unanswered(self, lid: str, cleared: datetime | None = None) -> tuple[datetime, str, str] | None:
        """The first thing they wrote that no person has answered."""
        done = max(self.person_out[lid] + self.talks[lid] + self.calls_in[lid] + ([cleared] if cleared else []),
                   default=None)
        for when, words, ch in sorted(self.inbound[lid]):
            if (done is None or when > done) and ("?" in words or not _ACK.match(words)):
                return when, words, ch
        return None

    def missed_call(self, lid: str, floor: datetime, cleared: datetime | None = None) -> datetime | None:
        """The first call from them nobody picked up and nobody has returned."""
        for when in sorted(self.rang_in[lid]):
            if when < floor or (cleared and when <= cleared):
                continue
            if any(abs(when - c) < timedelta(minutes=5) for c in self.calls_in[lid]):
                continue
            if any(o > when for o in self.calls_out[lid] + self.person_out[lid] + self.calls_in[lid]):
                continue
            return when
        return None


def said_packages(db, lead_ids: set[str], since: datetime) -> set[str]:
    """Customers whose call names two or more packages: the walkthrough hint
    (services/walkthrough.py), worked out in the database so no transcript is
    loaded. A hint, never proof."""
    from database import CallRecording, CallTranscript
    if not lead_ids:
        return set()
    low = func.lower(func.coalesce(CallTranscript.full_text, ""))
    named = sum((case((low.like(f"%{p}%"), 1), else_=0) for p in ("essential", "signature", "legacy")), 0)
    return {r[0] for r in db.query(CallRecording.lead_id).join(CallTranscript, CallTranscript.recording_id == CallRecording.id)
            .filter(CallRecording.lead_id.in_(lead_ids), CallRecording.is_voicemail.isnot(True),
                    CallRecording.created_at >= _iso(since), named >= 2).distinct().all()}


# ── who may see and do what ──────────────────────────────────────────────

class People:
    def __init__(self, db, now: datetime):
        from database import User
        from services.on_call import closer_name, on_call_now
        self.users = {u.username: u for u in db.query(User).all()}
        self._lower = {k.lower(): k for k in self.users}
        self._name = closer_name
        self.on_now = {u.username for u in on_call_now(db, now)}

    def key(self, who: str) -> str:
        """The login, whatever case; Stella's reminders say "alan"."""
        w = (who or "").strip().lower()
        return self._lower.get(w) or (self._lower.get("alanbonner", "") if w == "alan" else "")

    def name(self, who: str) -> str:
        u = self.users.get(who)
        return self._name(u.username, u.display_name) if u is not None else ""

    def away(self, who: str, scheduled: bool) -> bool:
        """The owner can't do it: account off, marked off, or (on a day with a
        schedule) not on shift now."""
        u = self.users.get(who)
        if u is None or u.disabled:
            return True
        if (u.availability_at or "") and (u.availability or "") == "off":
            return True
        return scheduled and who not in self.on_now


def may_work(user: dict, owner: str, *, open_to_team: bool) -> bool:
    """Admins: everything. A VA: their own, anything nobody owns, and somebody
    else's once it's overdue or that person is away."""
    return user.get("role") == "admin" or not owner or owner == user.get("sub") or open_to_team


# ── the queue ────────────────────────────────────────────────────────────

def _money(tiers) -> float | None:
    try:
        t = json.loads(tiers) if isinstance(tiers, str) else (tiers or {})
        vals = [float(t.get(k) or 0) for k in ("essential", "signature", "legacy")]
    except (ValueError, TypeError, AttributeError):
        return None
    vals = [v for v in vals if v > 0]
    return round(min(vals), 2) if vals else None


def next_try(last: datetime, staffed: Staffed) -> datetime:
    """When to try again: a different part of the day than the last try.
    Tried before 1 PM: after 4 PM that day. Tried later: the next staffed day
    from 10 AM."""
    local = last.astimezone(CENTRAL)
    want = local.replace(hour=16, minute=0, second=0, microsecond=0)
    if local.hour >= 13 or not staffed.open_at(want):
        want = (local + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
    return staffed.add(want, timedelta(0))


def sellable(lead) -> bool:
    return (not lead.do_not_contact and (lead.sales_stage or "") not in FINISHED_STAGES
            and (lead.status or "") not in ("archived", "closed", "won", "booked", "deleted"))


def why_not(db, lead) -> str:
    """Why this customer can't be worked right now, or "". Checked again the
    moment somebody claims them."""
    from services import sale_lifecycle as sl
    if lead.do_not_contact:
        return "They asked us to stop. Don't contact them."
    if sl.has_recorded_money(db, lead) or sl.has_open_sale(db, lead):
        return "They already paid. Nothing to sell here."
    if not sellable(lead):
        return "This customer is closed."
    return ""


def build(db, user: dict, now: datetime | None = None, *, only: str = "", split: bool = False) -> dict:
    """{"rows", "upcoming", "later", "counts", ...} for the Queue tab. `only` =
    just this customer (the check behind a claim or an outcome). `split` = one
    row per piece of work instead of one per customer (the three columns)."""
    from database import (Estimate, EstimatePresentation, FollowUpRun, Lead, Message, SalesCallOutcome,
                          SalesReplyHold, SalesWorkClaim, TaskFollowUp)
    from services import sales_callbacks as cb
    from services import sale_lifecycle as sl
    from services.contact_restrictions import channel_status, load_many
    now = now or now_utc()
    staffed, people = Staffed(db, now), People(db, now)
    paid = sl.paid_lead_ids(db)
    since = now - LOOKBACK

    tq = db.query(TaskFollowUp).filter(TaskFollowUp.status == "pending",
                                       TaskFollowUp.kind.in_((cb.KIND, "agreed_reconnect", "followup_touch", "closer_handback")))
    recent = _iso(since)
    if only:
        tasks = tq.filter(TaskFollowUp.lead_id == only).all()
        lq = db.query(Lead).filter(Lead.id == only)
    else:
        tasks = tq.all()
        wrote = db.query(Message.lead_id).filter(Message.direction == "inbound", Message.created_at >= recent,
                                                 Message.lead_id.isnot(None))
        lq = db.query(Lead).filter(
            Lead.id.in_({t.lead_id for t in tasks}) | (Lead.created_at >= recent) | (Lead.updated_at >= recent)
            | Lead.id.in_(wrote) | (Lead.callback_at != "") | Lead.form_data.like('%"va_callback"%')
            | Lead.form_data.like('%"callback_reminders"%'))
    leads = {l.id: l for l in lq.all() if l.id not in paid and sellable(l)}
    ids = set(leads)
    rec = Record(db, since, ids)

    outcomes: dict[str, object] = {}
    for o in db.query(SalesCallOutcome).filter(SalesCallOutcome.lead_id.in_(ids)).order_by(SalesCallOutcome.at).all():
        outcomes[o.lead_id] = o
    holds, cleared = {}, {}
    for h in db.query(SalesReplyHold).filter(SalesReplyHold.lead_id.in_(ids)).all():
        if h.status == "resolved":
            at = parse_iso(h.resolved_at)
            cleared[h.lead_id] = max(filter(None, (at, cleared.get(h.lead_id))), default=None)
        else:
            holds[h.lead_id] = h
    for lid, o in outcomes.items():
        if o.outcome != "no_answer":                      # they talked: what they'd asked is dealt with
            cleared[lid] = max(filter(None, (parse_iso(o.at), cleared.get(lid))))

    quotes: dict[str, object] = {}
    for e in (db.query(Estimate).filter(Estimate.lead_id.in_(ids), Estimate.status == "sent",
                                        Estimate.sent_at.isnot(None)).order_by(Estimate.sent_at).all()):
        quotes[e.lead_id] = e
    tries: dict[str, list] = defaultdict(list)
    presented: set[str] = set()
    for p in db.query(EstimatePresentation).filter(EstimatePresentation.lead_id.in_(ids)).all():
        if p.status == "presented":
            presented.add(p.lead_id)
        else:
            tries[p.lead_id].append(parse_iso(p.at))

    found: dict[str, list[dict]] = defaultdict(list)
    upcoming: list[dict] = []
    old: list[dict] = []

    def add(lid: str, typ: str, *, reason: str, next_: str, start: datetime, due: datetime, owner: str = "",
            state: str = "", ref: str = "", source: str = "", channel: str = "call", **extra) -> None:
        owner = people.key(owner)
        late = now > due
        if typ == "callback":
            tier = 2 if late else 1
        elif typ == "urgent":
            tier = 2
        elif typ in SLA_MINUTES:
            tier = 3
        else:
            tier = 4 if late and staffed.between(due, now) >= AGED else ROUTINE_TIER[typ]
        found[lid].append({"type": typ, "label": LABEL[typ], "reason": reason, "next": next_, "tier": tier,
                           "start_at": _iso(start), "due_at": _iso(due), "late": late,
                           "state": state or ("overdue" if late else "due"), "owner": owner, "ref": ref,
                           "source": source, "channel": channel, **extra})

    # 1. promises: the call-back tasks, then the two older stores
    history = cb.history(db, [t.id for t in tasks if t.kind == cb.KIND])
    has_task = set()
    for t in tasks:
        if t.kind not in (cb.KIND, "agreed_reconnect") or t.lead_id not in ids:
            continue
        has_task.add(t.lead_id)
        made = parse_iso(t.created_at) or now
        hist = history.get(t.id, [])
        calls = [c for c in rec.calls_out[t.lead_id] if c > made] + \
                [parse_iso(h["at"]) for h in hist if h["event"] == "attempted"]
        st = cb.state(t, calls, now)
        words = cb.when_words(t.due_at, t.due_end, t.all_day)
        verb = {"text": "Text", "email": "Email"}.get(t.action_type or "", "Call")
        row = dict(reason=(t.note or "They asked for a call").split("\n")[0], state=st["state"], ref=t.id, source="task",
                   owner=t.assigned_to, channel=t.action_type or "call", when=words, attempted=st["attempted"],
                   moved=sum(1 for h in hist if h["event"] == "rescheduled"))
        start = parse_iso(t.due_at) or made
        if st["state"] == "upcoming":
            upcoming.append({"lead_id": t.lead_id, "due_at": _iso(start), **row, "owner": people.key(t.assigned_to)})
            continue
        add(t.lead_id, "callback", next_=f"{verb} them. We promised {words}"
            + (". Tried, not reached yet" if st["attempted"] else ""), start=start,
            due=cb.deadline(t.due_at, t.due_end) or start, **row)
    for r in older_callbacks(db, leads.values(), rec):
        if r["lead_id"] in has_task or r["handled"]:
            continue
        start = r["when"]
        words = cb.when_words(_iso(start), "", False)
        row = dict(reason=r["why"] or "They asked for a call", owner=r["owner"], source=r["source"], when=words,
                   attempted=False, moved=0)
        if now - start > OLD_PROMISE:
            who = people.key(r["owner"])
            old.append({"lead_id": r["lead_id"], "name": leads[r["lead_id"]].contact_name or "", "due_at": _iso(start),
                        "late": True, "owner_name": people.name(who), "reason": row["reason"], "when": words})
        elif start > now + cb.EARLY:
            upcoming.append({"lead_id": r["lead_id"], "due_at": _iso(start), "state": "upcoming", "ref": "",
                             "channel": "call", **row, "owner": people.key(r["owner"])})
        else:
            add(r["lead_id"], "callback", start=start, due=start + cb.GRACE,
                next_=("They said they'd call us " if r["they_call"] else "Call them. We promised ") + words, **row)

    # 1b. the follow-up rep's customer needs a specialist: urgent, with no made-up time
    for t in tasks:
        if t.kind == "closer_handback" and t.lead_id in ids:
            at = parse_iso(t.created_at) or now
            tried = any(c > at for c in rec.calls_out[t.lead_id])
            add(t.lead_id, "urgent", start=at, due=staffed.add(at, timedelta(minutes=SLA_MINUTES["urgent"])), ref=t.id,
                owner=t.assigned_to or "", source="task", reason=(t.note or "They asked for a specialist").split("\n")[0],
                next_="Call them. No time was promised" + (". Tried, not reached yet" if tried else ""), attempted=tried)

    # 2. they called or wrote, and no person has answered
    for lid in ids:
        lead = leads[lid]
        at = rec.missed_call(lid, now - MISSED_CALL_DAYS, cleared.get(lid))
        if at is not None and not (lead.pipeline_version == "contact"
                                   and (parse_iso(lead.created_at) or at) < at - timedelta(days=3)):
            add(lid, "missed_call", reason="They called and nobody picked up", next_="Call them back", start=at,
                due=staffed.add(at, timedelta(minutes=SLA_MINUTES["missed_call"])), owner=lead.claimed_by or "")
        if lead.pipeline_version == "contact":
            continue                                       # not a lead (yet)
        got, hold = rec.unanswered(lid, cleared.get(lid)), holds.get(lid)
        if got is None and hold is not None:
            at = parse_iso(hold.last_message_at) or now
            got = next(((w, b, c) for w, b, c in sorted(rec.inbound[lid], reverse=True)
                        if abs(w - at) < timedelta(minutes=10)), (at, "They wrote to us", hold.channel or "sms"))
        if got is not None:
            ours = hold is not None and hold.status == "waiting_on_us"
            add(lid, "reply", reason=f'They wrote: "{got[1][:140]}"', start=got[0],
                next_=(f"We owe them: {hold.note}" if ours and hold.note else "Answer them, then say what happens next"),
                due=staffed.add(got[0], timedelta(minutes=SLA_MINUTES["reply"])),
                owner=(hold.owner if hold is not None else "") or "", channel="email" if got[2] == "email" else "text",
                ref=hold.id if hold is not None else "", held=hold is not None)

    # 3. nobody has called them yet
    for lid, lead in leads.items():
        came = max(filter(None, (parse_iso(lead.oncall_at), parse_iso(lead.created_at))), default=None)
        if (lead.pipeline_version == "contact" or came is None or now - came > NEW_LEAD_DAYS or lead.first_call_at
                or lid in quotes or (lead.sales_stage or "new_lead") != "new_lead" or lid in outcomes
                or any(c >= came - timedelta(minutes=5) for c in rec.calls_out[lid] + rec.talks[lid])):
            continue
        add(lid, "new_lead", reason="New lead, nobody has called yet", next_="Call them and walk through the consultation",
            start=came, due=staffed.add(came, timedelta(minutes=SLA_MINUTES["new_lead"])),
            owner=lead.claimed_by or ("" if lead.oncall_to == "__morning__" else lead.oncall_to or ""))

    # 4. an estimate nobody has walked them through
    waiting = {lid for lid, e in quotes.items() if lid not in presented
               and (parse_iso(e.sent_at) or since) >= since
               and (leads[lid].sales_stage or "") in ("estimate_sent", "")
               and leads[lid].pipeline_version != "contact" and leads[lid].sales_owner == "dashboard"}
    likely = said_packages(db, waiting, since)
    for lid in waiting - likely:
        e, sent = quotes[lid], parse_iso(quotes[lid].sent_at)
        # Tries: what was logged, plus calls since the quote (within 5 min = the same try).
        done = sorted(x for x in tries[lid] if x)
        for c in sorted(rec.calls_out[lid]):
            if c > sent and not any(abs(c - d) < timedelta(minutes=30) for d in done):
                done.append(c)
        if len(done) >= PRESENT_TRIES:
            continue
        due = next_try(max(done), staffed) if done else staffed.add(sent, timedelta(hours=1))
        if due > now:
            continue
        end = staffed.add(due, timedelta(hours=4))
        add(lid, "presentation", start=due, due=end, ref=e.id, owner=e.sent_by or "",
            reason="Estimate sent, nobody has gone over it with them",
            next_=f"Call and walk through the packages (try {len(done) + 1} of {PRESENT_TRIES})")

    # 5. follow-up calls from the sequence
    runs = {r.id: r for r in db.query(FollowUpRun).filter(
        FollowUpRun.id.in_({t.run_id for t in tasks if t.run_id})).all()}
    for t in tasks:
        run = runs.get(t.run_id or "")
        start = parse_iso(t.due_at)
        if t.kind != "followup_touch" or t.lead_id not in ids or run is None or run.status != "active" \
                or start is None or start > now:
            continue
        last = outcomes.get(t.lead_id)
        if any(c >= start for c in rec.calls_out[t.lead_id]) or (last is not None and (parse_iso(last.at) or start) > start):
            continue                                       # the call was made
        add(t.lead_id, "sequence", start=start, due=staffed.add(start, timedelta(hours=2)), owner=t.assigned_to or "",
            ref=t.id, source="sequence", reason="Quick check-in after the estimate",
            next_="Ask if there is anything else you can explain. With no call, a text goes to them instead")

    # 6. can't price it yet
    for lid, lead in leads.items():
        o = outcomes.get(lid)
        asked = o is not None and o.outcome == "missing_information"
        if (not asked and (lead.sales_stage or "") != "info_needed") or lead.pipeline_version == "contact":
            continue
        what = ", ".join(json.loads(o.detail_json or "{}").get("missing") or []) if asked else ""
        start = (parse_iso(o.next_due_at) or parse_iso(o.at)) if asked else (parse_iso(lead.sales_stage_at) or since)
        if start is None or start > now:
            continue
        add(lid, "missing_info", start=start, due=staffed.add(start, timedelta(hours=8)), owner=(o.actor if asked else "") or "",
            reason=f"We still need: {what}" if what else "We still need their information", next_="Get what's missing, then price it")

    # one row per customer
    claims = {c.lead_id: c for c in db.query(SalesWorkClaim).filter(SalesWorkClaim.expires_at > _iso(now)).all()}
    rows, later = [], []
    limits = load_many(db, [leads[lid] for lid in found])

    def _row(lid: str, items: list[dict]) -> None:
        lead, top = leads[lid], items[0]
        cs = channel_status(db, lead, now, preloaded=limits[lid])
        want = {"text": "sms"}.get(top["channel"], top["channel"])
        use = next((c for c in (want, "call", "sms", "email") if cs[c]["allowed"]), "")
        if not use:
            return                                         # nobody may reach them on any channel
        e, last, claim = quotes.get(lid), rec.last.get(lid), claims.get(lid)
        overdue = now > parse_iso(top["due_at"]) + OPEN_TO_TEAM_AFTER
        away = bool(top["owner"]) and people.away(top["owner"], staffed.scheduled)
        if not may_work(user, top["owner"], open_to_team=overdue or away):
            return
        rows.append({
            "lead_id": lid, "name": lead.contact_name or "", "address": lead.address or "",
            "phone": lead.contact_phone or "", "quote_from": _money(e.tiers) if e is not None else None,
            **top, "owner_name": people.name(top["owner"]), "owner_away": away, "use_channel": use,
            "contact_note": cs["summary"], "last_contact_at": _iso(last[0]) if last else "",
            "last_contact": last[1] if last else "", "also": [i["label"] for i in items[1:]],
            "claimed_by": claim.username if claim else "", "claimed_by_name": people.name(claim.username) if claim else "",
            "stage": lead.sales_stage or "", "ghl_contact_id": lead.ghl_contact_id or "",
            "ghl_location_id": lead.ghl_location_id or "",
        })

    for lid, items in found.items():
        o = outcomes.get(lid)
        snooze = parse_iso(o.next_due_at) if o is not None else None
        if snooze is not None and snooze > now:
            # We said "try again at 4": the routine reasons wait; a promise or
            # something they did since does not.
            # A promise we just tried and missed also waits, but stays on the
            # screen under "Trying again later", still marked overdue.
            kept = [i for i in items if (i["type"] == "callback" and o.outcome != "no_answer")
                    or (i["type"] in ("reply", "missed_call") and parse_iso(i["start_at"]) > parse_iso(o.at))]
            if not kept:
                i = min(items, key=lambda i: i["tier"])
                if may_work(user, i["owner"], open_to_team=False):
                    later.append({"lead_id": lid, "name": leads[lid].contact_name or "", "due_at": _iso(snooze),
                                  "label": i["label"], "reason": i["reason"], "late": i["late"],
                                  "owner": i["owner"], "owner_name": people.name(i["owner"])})
                continue
            items = kept
        items.sort(key=lambda i: (i["tier"], i["late"], i["due_at"]))
        for part in ([[i] for i in items] if split else [items]):
            _row(lid, part)
    rows.sort(key=lambda r: (r["tier"], r["late"], r["due_at"], r["lead_id"]))
    names = {}
    ahead = []
    for u in sorted(upcoming, key=lambda u: u["due_at"]):
        if u["lead_id"] in names or not may_work(user, u["owner"], open_to_team=False):
            continue
        names[u["lead_id"]] = 1
        ahead.append({**u, "name": leads[u["lead_id"]].contact_name or "", "owner_name": people.name(u["owner"])})
    counts = {t: sum(1 for r in rows if r["type"] == t) for t in TYPES}
    return {"rows": rows, "upcoming": ahead, "counts": counts, "late": sum(1 for r in rows if r["late"]),
            "old": sorted(old, key=lambda r: r["due_at"], reverse=True), "later": sorted(later, key=lambda r: r["due_at"]), "likely_presented": len(likely), "labels": LABEL, "now": _iso(now),
            "open_now": staffed.open_at(now), "from_schedule": staffed.scheduled,
            "missed_commitments": sum(1 for r in rows if r["type"] == "callback" and r["late"] and not r.get("attempted"))}


# ── call-backs saved before this queue existed ───────────────────────────

def older_callbacks(db, leads, rec: Record | None = None) -> list[dict]:
    """The three older stores, one per customer (the latest saved wins):
    Stella's reminders and a VA's own (lead.form_data), and a time heard on a
    call (lead.callback_at). handled = we called after it was set."""
    from database import CallRecording
    from services import va_callbacks
    from services.callbacks_today import _open_reminders
    leads = list(leads)
    heard = {l.callback_source for l in leads if l.callback_at and l.callback_source}
    set_at = dict(db.query(CallRecording.id, CallRecording.created_at).filter(CallRecording.id.in_(heard)).all()) if heard else {}
    out = []
    for lead in leads:
        found = []
        va = va_callbacks.get(lead)
        if va and not va.get("done_at"):
            found.append((parse_iso(va.get("set_at")), parse_iso(va["when"]), va["to"], va.get("why") or "", "va", False))
        for r in _open_reminders(lead):
            found.append((parse_iso(r.get("at") or ""), parse_iso(r["when"]), "alan", r.get("why") or "", "stella", False))
        if lead.callback_at:
            note = lead.callback_note or ""
            found.append((parse_iso(set_at.get(lead.callback_source or "", "")), parse_iso(lead.callback_at),
                          lead.callback_owner or "", note, "heard_on_call", "they'd call" in note))
        found = [f for f in found if f[1] is not None]
        if not found:
            continue
        at, when, owner, why, source, they = max(found, key=lambda f: f[0] or f[1])
        base = (at or when - timedelta(minutes=10)) + timedelta(minutes=2)
        after = [c for c in (rec.calls_out[lead.id] + rec.calls_in[lead.id] if rec is not None else []) if c > base]
        out.append({"lead_id": lead.id, "when": when, "owner": owner, "why": why, "source": source, "they_call": they,
                    "calls": sorted(after), "handled": bool(after)})
    return out


# ── claims ───────────────────────────────────────────────────────────────

def claim(db, lead_id: str, username: str, now: datetime | None = None) -> tuple[bool, str]:
    """(got it, who holds it). One conditional UPDATE, or an INSERT the primary
    key guards, so of two people tapping at once exactly one wins. Commits."""
    from database import SalesWorkClaim
    now = now or now_utc()
    vals = {"id": lead_id, "me": username, "now": _iso(now), "till": _iso(now + LEASE)}
    got = db.execute(text("UPDATE sales_work_claims SET username = :me, claimed_at = :now, expires_at = :till "
                          "WHERE lead_id = :id AND (username = :me OR expires_at <= :now)"), vals).rowcount == 1
    if not got:
        try:
            with db.begin_nested():
                db.add(SalesWorkClaim(lead_id=lead_id, username=username, claimed_at=vals["now"], expires_at=vals["till"]))
                db.flush()
            got = True
        except IntegrityError:
            pass
    db.commit()
    db.expire_all()
    row = db.query(SalesWorkClaim).filter(SalesWorkClaim.lead_id == lead_id).first()
    return got, (row.username if row else "")


def holder(db, lead_id: str, now: datetime | None = None) -> str:
    from database import SalesWorkClaim
    return (db.query(SalesWorkClaim.username)
            .filter(SalesWorkClaim.lead_id == lead_id, SalesWorkClaim.expires_at > _iso(now or now_utc())).scalar()) or ""


def release(db, lead_id: str, username: str) -> None:
    db.execute(text("DELETE FROM sales_work_claims WHERE lead_id = :id AND username = :me"),
               {"id": lead_id, "me": username})
    db.commit()


# ── every minute ─────────────────────────────────────────────────────────

def tick(now: datetime | None = None) -> dict:
    """Close follow-up call tasks whose call was made, and tell Alan once about
    each promise that was missed (sales_desk_alerts_on). Texts no customer."""
    from database import FollowUpRun, Lead, SalesCallOutcome, TaskFollowUp, get_db
    from services import sales_callbacks as cb, sales_flags, sales_tasks
    now = now or now_utc()
    out = {"closed": 0, "alerts": 0}
    db = get_db()
    try:
        if not sales_flags.is_on(db, sales_flags.SALES_DESK):
            return out
        tasks = db.query(TaskFollowUp).filter(TaskFollowUp.status == "pending",
                                              TaskFollowUp.kind.in_((cb.KIND, "followup_touch"))).all()
        rec = Record(db, now - LOOKBACK, {t.lead_id for t in tasks})
        logged = defaultdict(list)
        for lid, at in db.query(SalesCallOutcome.lead_id, SalesCallOutcome.at).filter(
                SalesCallOutcome.lead_id.in_({t.lead_id for t in tasks})).all():
            logged[lid].append(parse_iso(at))
        for t in tasks:
            start = parse_iso(t.due_at)
            if t.kind == "followup_touch" and t.run_id and start is not None \
                    and any(c >= start for c in rec.calls_out[t.lead_id]) and any(o and o >= start for o in logged[t.lead_id]):
                sales_tasks.finish_task(db, t, "called")
                out["closed"] += 1
        db.commit()
        if not sales_flags.is_on(db, sales_flags.SALES_DESK_ALERTS):
            return out
        for t in tasks:
            last = cb.deadline(t.due_at, t.due_end)
            if t.kind != cb.KIND or t.status != "pending" or last is None or not last < now < last + timedelta(hours=24):
                continue
            made = parse_iso(t.created_at) or last
            calls = [c for c in rec.calls_out[t.lead_id] if c > made]
            tried = any(h["event"] == "attempted" for h in cb.history(db, [t.id]).get(t.id, []))
            lead = db.query(Lead).filter(Lead.id == t.lead_id).first()
            if tried or calls or lead is None or why_not(db, lead):
                continue
            if cb.log(db, t, "missed_alert", actor="system", detail={"due_at": t.due_at}, key=f"{t.id}:{t.due_at}:missed"):
                db.commit()                                # saved first, so a send that errors never repeats
                from services.after_pay_hooks import alert_alan
                alert_alan(f"Missed call-back: {lead.contact_name or 'a customer'}, "
                           f"{cb.when_words(t.due_at, t.due_end, t.all_day)}. "
                           f"{People(db, now).name(t.assigned_to) or 'Nobody'} had it.")
                out["alerts"] += 1
        return out
    finally:
        db.close()
