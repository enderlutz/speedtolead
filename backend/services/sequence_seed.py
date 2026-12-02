"""Seed the two new dashboard follow-up sequences (sales sprint 2026-12-01).

  Sterling Sequence A - info needed  (family A, clock = lead created)
  Sterling Sequence B - estimate     (family B, clock = estimate delivered)

Both are enrolled only through followup_engine.enroll() (trigger_event is
blank). Every step is seeded enabled=False with approved_at='' : these are
DRAFTS until Alan approves each one (POST /api/followups/steps/{id}/approve).
Classes 2 (never reached) and 3 (talked, didn't buy) share Sequence B.

The cadence is the 28-touch draft from the sprint brief. Day offsets are
from the anchor; channels: call -> call_task (a task for the follow-up
specialist), SMS -> sms, Email -> email ("Subject: ..." first line), Mail ->
mail (never sends at launch). Steps 1 and 2 are the closer's day-0 attempts;
whether they belong in the 28 is still pending, so they stay disabled.

Text rules: plain ASCII, under 300 characters before the engine adds
"Reply STOP to opt out", no "20% off", no A&T, no first names
({{greeting}} = services.greeting.greet, the approved greeting). The
Christmas offer only appears through {{current_offer}}, which renders empty
after Friday, December 25, 2026.

Idempotent: a sequence that already exists is left exactly as it is (Alan
may have approved or edited it).
"""
from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

SEQ_A_NAME = "Sterling Sequence A — info needed"
SEQ_B_NAME = "Sterling Sequence B — estimate"

PENDING = "initial-call inclusion pending blueprint approval"

# (day_offset, kind) for the 28 touches. Step 2 = "day 0, within 1 hour".
CADENCE: list[tuple[float, str]] = [
    (0, "call_task"), (1 / 24, "call_task"), (1, "sms"), (2, "email"), (3, "call_task"),
    (4, "sms"), (5, "email"), (6, "sms"), (7, "sms"), (12, "call_task"),
    (21, "mail"), (30, "call_task"), (40, "sms"), (50, "email"), (60, "sms"),
    (75, "call_task"), (90, "sms"), (105, "email"), (120, "mail"), (140, "sms"),
    (160, "email"), (180, "call_task"), (210, "sms"), (240, "email"), (270, "mail"),
    (300, "sms"), (330, "call_task"), (365, "sms"),
]

MAIL_NOTE = "Postcard. Mail is off at launch (no vendor or budget yet); this step never sends."

TEXTS_A: list[str] = [
    # 1 d0 call (closer)
    "Closer's first call. Goal: get the fence address and which sides (inside, outside, both). " + PENDING,
    # 2 d0 +1h call (closer)
    "Closer's second try within the hour. Same goal: address and sides. If no answer, send the address text. " + PENDING,
    # 3 d1 sms
    "{{greeting}}, it's Alan, the project manager at Sterling Fence Staining. To price your fence I just need the address. Can you text it to me here?",
    # 4 d2 email
    "Subject: Your fence staining price\nHi, it's Alan with Sterling Fence Staining. I can get you a price today. I only need the address of the fence and which sides you want done: inside, outside or both. Just reply to this email.",
    # 5 d3 call
    "Follow-up call. Goal: get the address and the sides. No answer: short voicemail, we only need the address to send the price.",
    # 6 d4 sms
    "Hi, it's Alan from Sterling Fence Staining again. If it's easier, send a photo of the fence and the street name and I will do the rest. {{current_offer}}",
    # 7 d5 email
    "Subject: A quick question about your fence\nHi, it's Alan with Sterling Fence Staining. About how old is the fence? With that and the address I can send your price with three packages to pick from. Reply here anytime.",
    # 8 d6 sms
    "Hi, it's Alan at Sterling. Do you still want a price on your fence? Text me the address and I will send it the same day.",
    # 9 d7 sms
    "Hi, it's Alan from Sterling Fence Staining. I don't want to bug you. When you are ready for a fence price, text me the address and I will take care of it.",
    # 10 d12 call
    "Check-in call. Goal: get the address. Ask if the timing changed. If they want later, set a defer date.",
    # 11 d21 mail
    MAIL_NOTE,
    # 12 d30 call
    "Monthly call. Goal: get the address, or a yes / no / later. Later = set a defer date.",
    # 13 d40 sms
    "Hi, it's Alan from Sterling Fence Staining. Is the fence still on your list? Text me the address and you will have a price today.",
    # 14 d50 email
    "Subject: Your fence price, whenever you are ready\nHi, it's Alan with Sterling Fence Staining. We clean and stain fences all over the Houston area. Send the address of your fence and I will send a price with photos of our work. No visit needed.",
    # 15 d60 sms
    "Hi, it's Alan at Sterling. A clean, stained fence lasts years longer. Want a price? Just reply with your address.",
    # 16 d75 call
    "Call. Goal: is the fence still on the list? Get the address or a date to call back.",
    # 17 d90 sms
    "Hi, it's Alan from Sterling Fence Staining checking in. If your fence is still on the list, text me the address and I will send a price.",
    # 18 d105 email
    "Subject: Still thinking about your fence?\nHi, it's Alan with Sterling Fence Staining. If the fence is still on your list, reply with the address and which sides, and I will send your price the same day.",
    # 19 d120 mail
    MAIL_NOTE,
    # 20 d140 sms
    "Hi, it's Alan at Sterling Fence Staining. Spring is our busy time. Want a price before the rush? Text me the fence address.",
    # 21 d160 email
    "Subject: Fence price for this year\nHi, it's Alan with Sterling Fence Staining. Reply with the fence address and I will send a price with three packages side by side. It only takes a minute.",
    # 22 d180 call
    "Six-month call. Goal: still interested? Get the address, or close it out if they say no.",
    # 23 d210 sms
    "Hi, it's Alan from Sterling Fence Staining. Is your fence still on the list this year? Reply with the address and I will send a price.",
    # 24 d240 email
    "Subject: Checking in about your fence\nHi, it's Alan with Sterling Fence Staining. If you still want your fence cleaned and stained, reply with the address and I will send a price. If not, no problem.",
    # 25 d270 mail
    MAIL_NOTE,
    # 26 d300 sms
    "Hi, it's Alan at Sterling Fence Staining. Still want a price on your fence? Just text me the address.",
    # 27 d330 call
    "Last call of the year. Goal: get the address, or a clear no so we stop.",
    # 28 d365 sms
    "Hi, it's Alan from Sterling Fence Staining. It's been about a year since you asked about your fence. If you still want a price, text me the address. If not, no worries, this is my last text.",
]

TEXTS_B: list[str] = [
    # 1 d0 call (closer)
    "Closer's first call on the estimate. Goal: walk the three packages, offer two real open days, ask for the $250 to hold the day. " + PENDING,
    # 2 d0 +1h call (closer)
    "Closer's second try within the hour. Same goal. No answer: the estimate still goes out by 6 PM. " + PENDING,
    # 3 d1 sms
    "{{greeting}}, it's Alan, the project manager at Sterling Fence Staining. Did you get a chance to look at your estimate? Happy to answer any question. {{current_offer}}",
    # 4 d2 email
    "Subject: Your fence estimate\nHi, it's Alan with Sterling Fence Staining. Your estimate shows three packages side by side so you can pick what fits. If you have a question about colors, sides or timing, just reply. {{current_offer}}",
    # 5 d3 call
    "Call. Goal: answer questions, offer two real open days, ask for the $250 to hold the day. Price or discount question = Ready to close (a closer calls).",
    # 6 d4 sms
    "Hi, it's Alan at Sterling. We are booking the next couple of weeks now. Want me to hold a day for your fence? It takes $250 to hold it and the rest is paid when we finish.",
    # 7 d5 email
    "Subject: Not sure on the color?\nHi, it's Alan with Sterling Fence Staining. We bring color sticks on cleaning day so you can see them on your own fence before we stain. Reply with any question.",
    # 8 d6 sms
    "Hi, it's Alan from Sterling Fence Staining. Any questions on your estimate? If something on it doesn't look right, tell me and I will fix it.",
    # 9 d7 sms
    "Hi, it's Alan at Sterling. Checking in one more time this week on your fence estimate. Reply here or call this number when it works for you.",
    # 10 d12 call
    "Call. Goal: find the hold up (price, timing, spouse, other quotes). Offer two open days. Buy signal = Ready to close.",
    # 11 d21 mail
    MAIL_NOTE,
    # 12 d30 call
    "Monthly call. Goal: is the fence still on the list? Get a yes / no / later. Later = set a defer date.",
    # 13 d40 sms
    "Hi, it's Alan from Sterling Fence Staining. Is your fence still on the list? Your estimate is still there. Reply and I can hold a day for you.",
    # 14 d50 email
    "Subject: Your fence estimate is still here\nHi, it's Alan with Sterling Fence Staining. When you are ready, reply to this email or text us and we will hold a day for you. The rest is paid when the job is done.",
    # 15 d60 sms
    "Hi, it's Alan at Sterling. A clean, stained fence lasts years longer. Want me to hold a day for yours? Just reply here.",
    # 16 d75 call
    "Call. Goal: still on the list? Offer two open days, or set a date to call back.",
    # 17 d90 sms
    "Hi, it's Alan from Sterling Fence Staining checking in on your fence. If you want, I can send a fresh estimate and hold a day for you.",
    # 18 d105 email
    "Subject: Want a fresh estimate?\nHi, it's Alan with Sterling Fence Staining. It has been a few months. If your fence is still on the list, reply and I will send a fresh estimate with open days.",
    # 19 d120 mail
    MAIL_NOTE,
    # 20 d140 sms
    "Hi, it's Alan at Sterling Fence Staining. Spring is our busy time. Want to get your fence on the calendar before the rush?",
    # 21 d160 email
    "Subject: Getting on the calendar\nHi, it's Alan with Sterling Fence Staining. If you want your fence done this season, reply and I will send open days. It takes $250 to hold a day.",
    # 22 d180 call
    "Six-month call. Goal: still interested? Offer a fresh estimate, or close it out if they say no.",
    # 23 d210 sms
    "Hi, it's Alan from Sterling Fence Staining. Is your fence still on the list this year? Reply and I will send open days.",
    # 24 d240 email
    "Subject: Checking in about your fence\nHi, it's Alan with Sterling Fence Staining. If you still want your fence cleaned and stained, reply and I will send a fresh estimate. If not, no problem.",
    # 25 d270 mail
    MAIL_NOTE,
    # 26 d300 sms
    "Hi, it's Alan at Sterling Fence Staining. Still thinking about your fence? Reply here and I will send open days.",
    # 27 d330 call
    "Last call of the year. Goal: book it, or get a clear no so we stop.",
    # 28 d365 sms
    "Hi, it's Alan from Sterling Fence Staining. It's been about a year since your fence estimate. If you still want it done, reply here. If not, no worries, this is my last text.",
]

SEQUENCES = [
    ("A", SEQ_A_NAME, "Info needed: no address or scope yet. Clock starts when the lead comes in. "
                      "Ends when the estimate goes out (moved_to_B).", TEXTS_A),
    ("B", SEQ_B_NAME, "Estimate sent, no sale. Clock starts when the estimate is delivered. "
                      "Same steps for never reached (class 2) and talked, didn't buy (class 3).", TEXTS_B),
]


def check_text(kind: str, text: str) -> list[str]:
    """Problems with a draft text (empty list = fine)."""
    problems = []
    if not text.isascii():
        problems.append("not plain ASCII")
    low = text.lower()
    if "20%" in low or "a&t" in low:
        problems.append("banned offer/brand")
    if kind in ("sms", "email"):
        if len(text) >= 300 and kind == "sms":
            problems.append(f"{len(text)} chars")
    return problems


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def seed_sterling_sequences(db) -> dict:
    """Create Sequence A and B if missing. Returns {family: {id, created, steps}}."""
    from database import FollowUpSequence, FollowUpStep
    out: dict = {}
    for family, name, description, texts in SEQUENCES:
        assert len(texts) == len(CADENCE), (family, len(texts))
        seq = db.query(FollowUpSequence).filter(FollowUpSequence.name == name).first()
        if seq is not None:
            n = db.query(FollowUpStep).filter(FollowUpStep.sequence_id == seq.id).count()
            out[family] = {"id": seq.id, "created": False, "steps": n}
            continue
        seq_id = str(uuid.uuid4())
        db.add(FollowUpSequence(
            id=seq_id, name=name, description=description, trigger_event="",
            pause_on_events="", active=True, version=1,
            send_window_start_hour=8, send_window_end_hour=20, timezone="America/Chicago",
            created_at=_now(), updated_at=_now(), created_by="system", family=family,
        ))
        for i, ((day, kind), text) in enumerate(zip(CADENCE, texts)):
            db.add(FollowUpStep(
                id=str(uuid.uuid4()), sequence_id=seq_id, position=i,
                delay_hours=round(day * 24, 2), wait_kind="hours",
                channel="email" if kind == "email" else "sms",
                action_kind="send_message", variants=json.dumps({}),
                message_template=text, use_ai_personalization=False,
                created_at=_now(), updated_at=_now(),
                day_offset=float(day), kind=kind, approved_at="", approved_by="", enabled=False,
            ))
        db.commit()
        out[family] = {"id": seq_id, "created": True, "steps": len(CADENCE)}
        logger.info(f"Seeded {name} ({len(CADENCE)} draft steps, all disabled)")
    return out
