"""How old a customer's fence is, read by AI from the whole conversation
(follow-up 3, "I have a great idea for your fence", Alan 2026-12-13).

Alan: "reasonable conversational intelligence, not perfect data extraction."
Claude reads every real call (no voicemails, no archived calls) and the text
thread, and makes a sensible guess the way a person listening would:

  plain number            -> that number
  rough age               -> accepted ("probably 7" -> 7)
  a range                 -> the oldest number ("6 or 7" -> 7)
  sides of different ages -> the oldest side we're doing
  install year            -> worked out from the day it was said
  brand new / a few months-> "new"
  house age / time there  -> used when the talk ties it to the fence
  speaker labels          -> may be wrong; read who is talking from context
  not enough to go on     -> unknown (follow-up 3 uses the no-age wording)

One read per customer, kept in wrapped_cache (cadence "fence_age", no new
table) and redone only when a new call or text arrives. When the AI can't
run, the answer is "unknown" and nothing is stored, so the next try reads
again.

    read(db, lead_id)      -> FenceAge (age "unknown" when nothing usable)
    FenceAge.years_on(day) -> the estimated age on another day
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Optional

logger = logging.getLogger(__name__)

CADENCE = "fence_age"
PROMPT_VERSION = "1"
# Enough for a long first call plus follow-ups; the age is said early.
_MAX_CHARS = 24_000
NEW_YEARS = 0.25            # "brand new" / "a few months", as a number for comparing
# A conversation with none of these words can't hold a fence age: no AI read needed.
_MENTIONS = re.compile(r"\b(old|new|years?|yrs?|months?|built|install\w*|put (?:it|the fence|that) in|replac\w*|"
                       r"(?:19|20)\d\d)\b", re.I)

PROMPT = """You read everything a Houston fence staining company (Sterling) and one
customer said to each other: recorded calls and text messages, oldest first, each
with its date. Work out roughly how old the customer's FENCE is.

Be a sensible listener, not a strict parser. A reasonable estimate is what we want.

Rules:
- A plain number ("eight years") -> that number.
- A rough age ("probably 7", "about a year", "maybe 10") -> accept it.
- A range ("6 or 7", "5 to 8", "a couple years" = 2) -> the OLDEST number.
- Sides of different ages -> the OLDEST side that is part of the job (ignore a side
  they said we are not doing, or the neighbor's side).
- An install year or date ("put it in in 2020", "March 2025") -> work out the age
  from the date of that call or text.
- Brand new, just built, or a few months old -> "new".
- The age of the house, or how long they have lived there, counts only when the
  conversation ties it to the fence ("the house is 3 years old so the fence is too",
  "the fence was here when we moved in 10 years ago" -> at least 10). Otherwise ignore it.
- Speaker labels in the transcripts are often wrong (the customer's answer may be
  labelled as the rep). Use the flow of the conversation to tell who said what. The
  rep GUESSING an age the customer never agreed to does not count.
- If they corrected themselves, or a later call says something different, use the
  latest.
- The form/estimate answer (a bucket like "6-15 years") is only a weak hint. Never
  use it alone.
- Not enough to go on -> "unknown". Do not invent an age.

Return ONLY a JSON object:
{
  "age": "years" | "new" | "unknown",
  "years": number or null,      // when age is "years": the estimate, as of said_on
  "said_on": "YYYY-MM-DD" or "", // the date of the call/text the estimate comes from
  "how": "plain" | "rough" | "range" | "sides" | "install_year" | "house" | "new" | "unknown",
  "quote": "the customer's words it comes from, short",
  "why": "one short sentence"
}"""


@dataclass
class FenceAge:
    age: str = "unknown"             # years | new | unknown
    years: Optional[float] = None    # the estimate on said_on (NEW_YEARS for "new")
    said_on: Optional[date] = None
    how: str = "unknown"
    quote: str = ""
    why: str = ""

    @property
    def known(self) -> bool:
        return self.age in ("years", "new") and self.years is not None and self.said_on is not None

    @property
    def sides(self) -> bool:
        return self.how == "sides"

    def years_on(self, day: date) -> Optional[float]:
        """The estimated age on another day (the age said + the time since)."""
        if not self.known:
            return None
        return max(0.0, self.years + (day - self.said_on).days / 365.25)

    def as_dict(self) -> dict:
        return {"age": self.age, "years": self.years, "said_on": self.said_on.isoformat() if self.said_on else "",
                "how": self.how, "quote": self.quote[:240], "why": self.why[:240]}


def _day(iso) -> Optional[date]:
    from zoneinfo import ZoneInfo
    if isinstance(iso, datetime):
        t = iso
    else:
        try:
            t = datetime.fromisoformat(str(iso or "").replace("Z", "+00:00"))
        except ValueError:
            return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return t.astimezone(ZoneInfo("America/Chicago")).date()


def _speaker_names(speaker_map) -> dict:
    try:
        m = json.loads(speaker_map or "{}") if isinstance(speaker_map, str) else dict(speaker_map or {})
    except (ValueError, TypeError):
        m = {}
    return {str(k): ("Customer" if str(v).strip().lower() == "customer" else "Sterling") for k, v in m.items()}


def _call_text(segments, speaker_map, transcript: str = "") -> str:
    try:
        segs = json.loads(segments or "[]") if isinstance(segments, str) else list(segments or [])
    except (ValueError, TypeError):
        segs = []
    names = _speaker_names(speaker_map)
    lines = []
    for s in segs:
        t = str((s or {}).get("text") or "").strip()
        if t:
            lines.append(f"{names.get(str((s or {}).get('speaker')), 'Speaker ' + str((s or {}).get('speaker')))}: {t}")
    return "\n".join(lines) or (transcript or "").strip()


def conversation(db, lead_id: str) -> tuple[str, str]:
    """(the whole conversation as text, a fingerprint of what's in it)."""
    from database import CallRecording, CallTranscript, Lead, Message
    parts: list[tuple[str, str]] = []
    keys: list[str] = []
    rows = (db.query(CallTranscript.recording_id, CallTranscript.segments, CallTranscript.speaker_map,
                     CallTranscript.full_text, CallRecording.created_at)
            .join(CallRecording, CallRecording.id == CallTranscript.recording_id)
            .filter(CallTranscript.lead_id == lead_id, CallRecording.is_voicemail.is_(False),
                    CallRecording.is_archived.isnot(True))
            .all())
    for rec_id, segs, smap, text, at in rows:
        body = _call_text(segs, smap, text)
        if body:
            parts.append((str(at or ""), f"=== Call on {_day(at)} ===\n{body}"))
            keys.append(f"c:{rec_id}")
    msgs = (db.query(Message.id, Message.direction, Message.body, Message.created_at)
            .filter(Message.lead_id == lead_id).all())
    for mid, direction, body, at in msgs:
        b = " ".join(str(body or "").split())
        if b:
            who = "Customer" if direction == "inbound" else "Sterling"
            parts.append((str(at or ""), f"--- Text on {_day(at)} --- {who}: {b}"))
            keys.append(f"m:{mid}")
    parts.sort(key=lambda p: p[0])
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    hint = ""
    if lead is not None:
        from services import company_cam
        hint = company_cam.fence_age(db, lead)
    text = "\n\n".join(p[1] for p in parts)
    if len(text) > _MAX_CHARS:                     # keep the start (the age is asked early) and the latest
        text = text[: _MAX_CHARS * 2 // 3] + "\n\n[...]\n\n" + text[-_MAX_CHARS // 3:]
    if hint:
        text = f"Form/estimate fence age answer (weak hint): {hint}\n\n{text}"
    fp = hashlib.sha1(("|".join(sorted(keys)) + f"|{hint}|v{PROMPT_VERSION}").encode()).hexdigest()[:16]
    return (text if parts else ""), fp


def from_answer(parsed: dict) -> FenceAge:
    """The AI's JSON -> FenceAge; anything that doesn't add up is unknown."""
    p = parsed or {}
    age = str(p.get("age") or "unknown").strip().lower()
    said_on = None
    try:
        said_on = date.fromisoformat(str(p.get("said_on") or "")[:10])
    except ValueError:
        said_on = None
    out = FenceAge(how=str(p.get("how") or "unknown").strip().lower(), quote=str(p.get("quote") or "").strip(),
                   why=str(p.get("why") or "").strip())
    if age == "new" and said_on:
        out.age, out.years, out.said_on = "new", NEW_YEARS, said_on
    elif age == "years" and said_on:
        try:
            y = float(p.get("years"))
        except (TypeError, ValueError):
            y = -1
        if 0 <= y <= 60:
            out.age, out.years, out.said_on = ("new", NEW_YEARS, said_on) if y < 1 else ("years", y, said_on)
    return out


def _load(db, lead_id: str, fp: str) -> Optional[FenceAge]:
    from database import WrappedCache
    row = db.query(WrappedCache).filter(WrappedCache.id == f"{CADENCE}:{lead_id}").first()
    if row is None or row.period_key != fp:
        return None
    try:
        return from_answer(json.loads(row.payload_json or "{}"))
    except (ValueError, TypeError):
        return None


def _save(db, lead_id: str, fp: str, parsed: dict) -> None:
    from database import WrappedCache
    now = datetime.now(timezone.utc).isoformat()
    rid = f"{CADENCE}:{lead_id}"
    row = db.query(WrappedCache).filter(WrappedCache.id == rid).first()
    payload = json.dumps(parsed)[:4000]
    try:
        if row is None:
            db.add(WrappedCache(id=rid, cadence=CADENCE, period_key=fp, payload_json=payload, generated_at=now))
        else:
            row.period_key, row.payload_json, row.generated_at = fp, payload, now
        db.commit()
    except Exception as e:  # noqa: BLE001 - the read still counts for this send
        db.rollback()
        logger.warning(f"fence_age_ai: could not keep the read for {lead_id}: {e}")


def ask(text: str) -> Optional[dict]:
    """One AI read. None when it didn't run (no key, error, bad answer)."""
    from services.call_intent import ask_claude_json
    res = ask_claude_json(PROMPT, text, max_tokens=400)
    return res.get("parsed") if res.get("ok") else None


def read(db, lead_id: str, *, allow_ai: bool = True) -> FenceAge:
    """This customer's fence age, from the kept read when nothing new was said,
    else a fresh AI read (allow_ai) that is then kept."""
    if not lead_id:
        return FenceAge(why="no customer")
    text, fp = conversation(db, lead_id)
    if not text:
        return FenceAge(why="no conversation")
    if not _MENTIONS.search(text.split("\n\n", 1)[-1] if text.startswith("Form/") else text):
        return FenceAge(why="age never came up")
    kept = _load(db, lead_id, fp)
    if kept is not None:
        return kept
    if not allow_ai:
        return FenceAge(why="not read yet")
    parsed = ask(text)
    if parsed is None:
        return FenceAge(why="AI read didn't run")
    _save(db, lead_id, fp, parsed)
    return from_answer(parsed)
