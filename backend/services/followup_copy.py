"""Renders approved Sequence B copy (handoff 2026-12-05 §5).

The approved scripts keep the owner's own tokens: [first_name], [city],
[agent], [verified_project_city], [video_url], [verified_article_url] and
[offer:<clause>] (a sentence the active promotion supplies, word for word).
Nothing here writes text: it only fills verified values in, and refuses to
send when something it needs is missing. A bracket never reaches a customer.

Rules:
  [first_name]            first word of the name, Title Case, letters only;
                          missing -> "there" ("Hey there!")
  [city]                  the customer's own city; missing -> " in [city]"
                          is dropped, anywhere else -> blocked
  [verified_project_city] the pictured job's real town (#3, 2026-12-13); missing -> blocked
  [relative_finish_day]   when the pictured job was finished, said from the send day; missing -> blocked
  [project_age_fence]     "an 8-year-old fence" (#3 version A); missing -> blocked
  [agent]                 the real person; missing -> blocked (never invented)
  [video_url] / [verified_article_url]
                          a verified live link; missing -> blocked
  [promotion_deadline]    #7: the free second coat's last day ("December 25"), read at send time; missing -> blocked
  [estimate_url]          #7: the customer's own estimate link (https); missing -> blocked
  [offer:<key>]           the promotion's approved clause; missing -> blocked
                          (variant selection picks the no-offer wording first)

Texts (sms) are made plain ASCII (curly quotes, dashes) so one text stays one
GSM-7 bill; MMS and email keep the owner's punctuation.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

_TOKEN = re.compile(r"\[([a-z_]+)(?::([a-z0-9_]+))?\]")

_ASCII = {
    "‘": "'", "’": "'", "“": '"', "”": '"',
    "–": "-", "—": " - ", "…": "...", " ": " ",
}

GSM7 = set(
    "@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞ ÆæßÉ!\"#¤%&'()*+,-./0123456789:;<=>?"
    "¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà"
)
GSM7_EXT = set("^{}\\[~]|€")


@dataclass
class Rendered:
    text: str = ""
    blocked: str = ""                 # "" = OK to send; else the reason
    dropped: list[str] = field(default_factory=list)   # optional bits left out (e.g. "city")
    segments: int = 0                 # SMS bill count (texts only)
    encoding: str = ""                # GSM-7 | UCS-2 (texts only)


def first_name(full_name: str) -> str:
    """'MICHAEL j. smith' -> 'Michael'; '' or junk -> ''."""
    word = (full_name or "").strip().split(" ")[0] if (full_name or "").strip() else ""
    word = re.sub(r"[^A-Za-z'\-]", "", word)
    if len(word) < 2:
        return ""
    return "-".join(p[:1].upper() + p[1:].lower() for p in word.split("-"))


def to_ascii(text: str) -> str:
    out = text
    for k, v in _ASCII.items():
        out = out.replace(k, v)
    out = re.sub(r"[ \t]{2,}", " ", out)
    return out


def sms_segments(text: str) -> tuple[int, str]:
    """(segments, encoding) for a text message."""
    if all(c in GSM7 or c in GSM7_EXT for c in text):
        units = sum(2 if c in GSM7_EXT else 1 for c in text)
        return (1 if units <= 160 else -(-units // 153)), "GSM-7"
    n = len(text.encode("utf-16-le")) // 2
    return (1 if n <= 70 else -(-n // 67)), "UCS-2"


def render(template: str, values: dict, offer_clauses: Optional[dict] = None, *, channel: str = "sms") -> Rendered:
    """Fill a template. `values`: first_name (raw full name OK), greeting_name
    ("Mr. Cullen", wins over first_name when set), city, agent,
    verified_project_city, video_url, verified_article_url."""
    offer_clauses = offer_clauses or {}
    r = Rendered()
    text = template

    # "Mr. Cullen" when the call told us how they sound (Alan, 2026-12-10),
    # else the first name. greeting_name is already final, never re-cut.
    fn = (values.get("greeting_name") or "").strip() or first_name(values.get("first_name") or "")
    text = text.replace("[first_name]", fn or "there")
    if not fn:
        r.dropped.append("first_name")

    for opt in ("city",):
        val = (values.get(opt) or "").strip()
        if val:
            text = text.replace(f"[{opt}]", val)
        else:
            before = text
            text = text.replace(f" in [{opt}]", "")
            if text != before:
                r.dropped.append(opt)

    for req in ("agent", "video_url", "owner_video_url", "verified_article_url", "upgrade_savings",
                "verified_family_name", "verified_project_city", "relative_finish_day", "project_age_fence",
                "promotion_deadline", "estimate_url"):
        if f"[{req}]" in text:
            val = (values.get(req) or "").strip()
            if not val:
                r.blocked = f"missing_{req}"
                return r
            if req.endswith("_url") and not (val.startswith("https://") and " " not in val):
                r.blocked = f"unverified_{req}"           # never an http or broken link
                return r
            text = text.replace(f"[{req}]", val)

    def _offer(m: re.Match) -> str:
        return "\x00" if m.group(1) != "offer" else (offer_clauses.get(m.group(2) or "", "") or "\x00")

    text = _TOKEN.sub(lambda m: _offer(m) if m.group(1) == "offer" else m.group(0), text)
    if "\x00" in text:
        r.blocked = "missing_offer_clause"
        return r
    left = _TOKEN.search(text) or re.search(r"\[[^\]]*\]", text)
    if left:
        r.blocked = f"unresolved_token:{left.group(0)}"
        return r

    if channel in ("sms", "backup_sms"):
        text = to_ascii(text)
    text = "\n".join(ln.rstrip() for ln in text.splitlines()).strip()
    r.text = text
    if channel in ("sms", "backup_sms"):
        r.segments, r.encoding = sms_segments(text)
    return r
