"""What the CUSTOMER said, so Alan knows who to call today.

Not to be confused with services/call_analyzer.py, which is the AI Call Coach.
That one grades Olga's intake technique and says so in its own prompt: "This is
NOT a sales call. Do NOT grade her on closing skill, objection handling, or
pitching." Its close_likelihood field means *was the intake complete* — across
713 analysed calls it reads 352 "unknown" and 343 "needs_followup" — and its
next_action is advice for Olga, not a step for the customer.

Useful, but it answers a different question. Running more calls through it
produces more critiques of Olga and nothing about who is close to buying.

This module reads the same transcript from the other side of the conversation:
what the customer wanted, what is stopping them, what they committed to, and
when they said to call back. That is what a callback list can rank on.

Two rules, both learned the expensive way elsewhere in this codebase:

  Never invent a commitment or a callback date. An empty field is correct and
  useful; a plausible fabrication sends Alan to call someone who never asked
  to be called, and he stops trusting the list.

  Dates resolve through clock.resolve_relative_day against Houston time. "Next
  Tuesday" said on a call is meaningless without the day it was said on, and a
  weekday is derived from the date, never the other way round.
"""

from __future__ import annotations

import json
import logging
import re

import clock
from config import get_settings

logger = logging.getLogger(__name__)

# Long transcripts cost tokens and add nothing after a point — the buying
# signal is in what was said, not in every minute of it.
_MAX_TRANSCRIPT_CHARS = 12_000

# Anthropic won't cache a system block below ~1024 tokens, and rejects the
# request rather than ignoring the hint. ~4 chars per token, with headroom.
_CACHE_MIN_CHARS = 5_000

TEMPERATURES = ("hot", "warm", "cold", "unknown")

# The three packages, as the estimate's tiers name them.
PACKAGES = ("essential", "signature", "legacy")

BLOCKERS = (
    "price", "timing", "spouse_or_partner", "competitor", "scope_unclear",
    "access", "waiting_on_us", "none", "unknown",
)


_PROMPT = """You read one recorded call between Sterling Fence Staining and a
customer, and report what the CUSTOMER said. You are not evaluating the rep.

Sterling stains and restores fences in the Houston area. A typical path is:
customer enquires, we send a written estimate with three tiers, then someone
follows up to close and get the job on the calendar.

Your output decides who gets called today, so a wrong confident answer is worse
than an honest empty one.

Return ONLY a JSON object, no prose around it:

{
  "wanted": "What the customer actually asked for, in their terms. Empty string if the call never got there.",
  "blocker": "ONE of: price | timing | spouse_or_partner | competitor | scope_unclear | access | waiting_on_us | none | unknown",
  "blocker_detail": "One sentence on the blocker, quoting them where you can. Empty if blocker is none or unknown.",
  "commitment": "Something the customer said THEY would do, close to verbatim. Empty string if they committed to nothing.",
  "callback_phrase": "The customer's own words about when to follow up, or that they can't talk or don't want a call for now, e.g. 'call me after Thursday', 'I'm at work, just text me', 'we're on vacation all this week'. Empty string if they never said.",
  "temperature": "hot | warm | cold | unknown",
  "one_line": "One line Alan reads in two seconds before he dials.",
  "brief": "Three to five plain sentences for the person making the next call: what the customer wants (which sides, color, tier if they picked one), where it stands (what was quoted or sent and when, what they said last), what is in the way, and what to do or say on this call. Only what the transcript supports.",
  "quoted_price_mentioned": true or false,
  "package_wanted": "ONE of: essential | signature | legacy | none. The package the CUSTOMER said they want or like best (Essential Seal, Signature Finish, Legacy Finish). none if they never said, only asked about them, or only the rep named or recommended one."
}

HOW TO JUDGE TEMPERATURE — about the customer buying, not about call quality:
  hot     — asked to schedule, asked about start dates, accepted a price, or
            pushed to move forward.
  warm    — engaged and interested, but something is unresolved.
  cold    — declined, went quiet, said not now with no date, or already used
            somebody else.
  unknown — the call was too short, was a wrong number, went to voicemail, or
            never reached the subject at all.

RULES:
- Report only what is in the transcript. Never infer a commitment, a date or a
  price that was not spoken.
- "callback_phrase" is the customer's words, NOT a date you calculated. Leave
  it empty rather than guessing. The date is computed elsewhere.
- A rep saying "I'll follow up Tuesday" is NOT a customer commitment.
- If the transcript is empty, unintelligible or clearly not a customer call,
  return temperature "unknown" and leave the text fields empty.
- Do not include advice for the rep. That is another system's job.
- "package_wanted" needs the customer's own choice ("let's do the Legacy", "I
  like the solid one best", "the middle one", "yes, the Signature"). A rep
  saying "most people pick Signature" with no yes from the customer is none.
  Solid stain = legacy, semi-transparent = signature, clear sealer = essential.
  If they changed their mind on the call, use their last choice.
"""


def _empty(reason: str = "", *, ok: bool = False) -> dict:
    return {
        # False means the extraction did not actually run — no API key, no
        # credit, a bad response. The caller MUST NOT record a result for
        # these: writing an empty row would mark the call permanently done
        # and it would never be retried, so one credit outage would silently
        # blank out the whole backlog.
        "ok": ok,
        "wanted": "",
        "blocker": "unknown",
        "blocker_detail": "",
        "commitment": "",
        "callback_phrase": "",
        "callback_at": "",
        "temperature": "unknown",
        "one_line": reason,
        "brief": "",
        "quoted_price_mentioned": False,
        "package_wanted": "",
    }


def _coerce(value: str, allowed: tuple[str, ...], fallback: str) -> str:
    v = (value or "").strip().lower().replace(" ", "_")
    return v if v in allowed else fallback


# Room for the whole answer. 800 was enough for the one-liner era; with the
# brief added, the long reads — exactly the ones worth having — ran out of
# tokens mid-object and failed as "no object found", 4 to 9 per hundred.
_MAX_ANSWER_TOKENS = 1600


def ask_claude_json(system_text: str, user_text: str, *,
                    max_tokens: int = _MAX_ANSWER_TOKENS) -> dict:
    """One call to Claude that must come back as a JSON object.

    Returns {"ok": True, "parsed": {...}} or {"ok": False, "reason": "..."}.
    Shared by the call reader and the text reader (services/thread_intent.py)
    so the two can't drift apart on the parts that have already gone wrong
    once each: the missing-key path, the cache_control floor, and carrying
    the real exception text out to where someone can read it.
    """
    settings = get_settings()
    api_key = (getattr(settings, "anthropic_api_key", "") or "").strip()
    if not api_key:
        logger.warning("call_intent: no Anthropic key configured")
        return {"ok": False, "reason": "Not analysed — no API key."}

    # Prompt caching has a floor: a cache_control block must be at least
    # ~1024 tokens on Sonnet, and a shorter one is REJECTED rather than
    # silently passed through uncached. The call prompt is around 580
    # tokens, so asking to cache it failed every single call — 762
    # extractions produced nothing at all, consistently, which is what a
    # hard 400 looks like from the outside. Decide from the actual length so
    # this can't come back if a prompt is later grown or trimmed.
    system_block: dict = {"type": "text", "text": system_text}
    if len(system_text) >= _CACHE_MIN_CHARS:
        system_block["cache_control"] = {"type": "ephemeral"}

    try:
        from anthropic import Anthropic
        client = Anthropic(api_key=api_key)
        response = client.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=max_tokens,
            system=[system_block],
            messages=[{"role": "user", "content": user_text}],
        )
        raw = response.content[0].text if response.content else ""
        stop_reason = getattr(response, "stop_reason", "") or ""
    except Exception as e:
        # Carry the actual exception, not a generic label. "extraction failed"
        # told me nothing three separate times — the class and message are the
        # whole diagnosis, and they reach the heartbeat from here.
        logger.error(f"call_intent: Claude call failed: {type(e).__name__}: {e}")
        return {"ok": False, "reason": f"Claude error — {type(e).__name__}: {e}"[:400]}

    clean = raw.strip()
    if clean.startswith("```"):
        clean = clean.split("\n", 1)[1] if "\n" in clean else clean
        clean = clean.rsplit("```", 1)[0]
    clean = _repair_escapes(clean)
    try:
        parsed = json.loads(clean)
    except (json.JSONDecodeError, ValueError):
        # The model was asked for ONLY a JSON object and mostly obliges, but
        # on the first live run a few answers came wrapped in prose ("Looking
        # at this thread, I can see...") or trailed by a note after the
        # closing brace. The object is still in there; take it.
        parsed = _first_json_object(clean)
        if parsed is None:
            if stop_reason == "max_tokens":
                # Say what actually happened. "No object found" on an answer
                # that visibly starts with one is a riddle; "cut off" is a fix.
                logger.error(f"call_intent: answer cut off at {max_tokens} tokens")
                return {"ok": False,
                        "reason": f"Cut off — answer hit max_tokens={max_tokens} before the object closed"}
            logger.error(f"call_intent: unparseable JSON | raw={clean[:200]!r}")
            # Both ends: the start of a broken answer usually looks fine,
            # and the end is where it went wrong.
            return {"ok": False,
                    "reason": f"Bad JSON — no object found | starts: {clean[:110]!r} | ends: {clean[-110:]!r}"[:400]}
    if not isinstance(parsed, dict):
        return {"ok": False, "reason": f"Bad JSON — not an object: {clean[:120]!r}"}
    return {"ok": True, "parsed": parsed}


# Every backslash and the character after it, as a unit — so an escaped
# backslash ("\\") is consumed as a pair and the character after the pair
# is never mistaken for a bad escape.
_ESCAPE = re.compile(r"\\(.)", re.S)


def _repair_escapes(text: str) -> str:
    """Drop the backslash from escapes JSON doesn't allow.

    The common case is the model quoting a customer inside a string —
    "Customer said \\'no\\'" — which json.loads rejects outright. A valid
    answer has no such escape, so this is a no-op on the happy path.
    """
    def fix(m: re.Match) -> str:
        ch = m.group(1)
        return m.group(0) if ch in '"\\/bfnrtu' else ch
    return _ESCAPE.sub(fix, text)


def _first_json_object(text: str) -> dict | None:
    """The first balanced {...} in `text` that parses, or None.

    Walks braces while honouring strings, so a brace inside a quoted value
    ("wants a {gate}") doesn't end the object early.
    """
    start = text.find("{")
    while start != -1:
        depth = 0
        in_str = False
        escape = False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        obj = json.loads(text[start:i + 1])
                    except (json.JSONDecodeError, ValueError):
                        break
                    if isinstance(obj, dict):
                        return obj
                    break
        start = text.find("{", start + 1)
    return None


def intent_fields(parsed: dict) -> dict:
    """The model's answer, coerced onto the known vocabularies.

    Anything off-menu ("scorching") falls back to unknown rather than
    reaching the ranking as a string nobody compares against.
    """
    return {
        "wanted": str(parsed.get("wanted") or "").strip(),
        "blocker": _coerce(parsed.get("blocker", ""), BLOCKERS, "unknown"),
        "blocker_detail": str(parsed.get("blocker_detail") or "").strip(),
        "commitment": str(parsed.get("commitment") or "").strip(),
        "callback_phrase": str(parsed.get("callback_phrase") or "").strip(),
        "temperature": _coerce(parsed.get("temperature", ""), TEMPERATURES, "unknown"),
        "one_line": str(parsed.get("one_line") or "").strip(),
        "brief": str(parsed.get("brief") or "").strip()[:1500],
        "quoted_price_mentioned": bool(parsed.get("quoted_price_mentioned")),
        "package_wanted": _coerce(parsed.get("package_wanted", ""), PACKAGES, ""),
    }


def customer_context(lead_context: dict | None) -> str:
    """The "CUSTOMER: name — address" line both readers put above the text."""
    if not lead_context:
        return ""
    name = (lead_context.get("contact_name") or "").strip()
    address = (lead_context.get("address") or "").strip()
    if not (name or address):
        return ""
    return f"\n\nCUSTOMER: {name}{f' — {address}' if address else ''}"


def extract_intent(transcript_text: str, *, call_date: str = "",
                   lead_context: dict | None = None) -> dict:
    """Pull the customer-side signal out of one transcript.

    `call_date` is the Houston day the call happened ("YYYY-MM-DD"). It is what
    makes "next Tuesday" mean anything — a relative phrase resolves against the
    day it was spoken, not against today.

    Never raises. A failure returns the empty shape, because one unparseable
    call must not stop a backlog run.
    """
    text = (transcript_text or "").strip()
    if not text:
        # Nothing to read is a real answer, not a failure — don't retry it.
        return _empty("No transcript.", ok=True)

    if len(text) > _MAX_TRANSCRIPT_CHARS:
        text = text[:_MAX_TRANSCRIPT_CHARS] + "\n[transcript truncated]"

    context = customer_context(lead_context)
    if call_date:
        context += f"\nCALL DATE: {clock.echo_day(call_date)}"

    answer = ask_claude_json(_PROMPT, f"CALL TRANSCRIPT:{context}\n\n{text}")
    if not answer["ok"]:
        return _empty(answer["reason"])

    out = {"ok": True, **intent_fields(answer["parsed"])}
    out["callback_at"] = resolve_callback(out["callback_phrase"], call_date)
    return out


def resolve_callback(phrase: str, call_date: str = "") -> str:
    """Turn the customer's words into an absolute Houston date, or "".

    Deliberately strict. The model returns a PHRASE and the date is computed
    here, so a hallucinated date can never reach the callback list — the worst
    case is an unparseable phrase, which yields "" and simply doesn't schedule
    anything.

    Resolved against the day of the CALL, not today: "Tuesday" said three weeks
    ago meant that week's Tuesday.
    """
    phrase = (phrase or "").strip()
    if not phrase:
        return ""
    basis = None
    if call_date:
        parsed = clock.parse_iso(f"{call_date[:10]}T12:00:00+00:00")
        if parsed:
            basis = parsed
    resolved = clock.resolve_relative_day(phrase, now=basis)
    return resolved.date if resolved else ""
