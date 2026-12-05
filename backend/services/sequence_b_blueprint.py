"""Sterling Sequence B, owner blueprint of 2026-12-05 (the post-estimate
follow-ups). Source: Sterling-Sales-Follow-Up-Implementation-Handoff.md.

This file IS the approved copy, versioned. It replaces the 28-touch draft in
services/sequence_seed.py as the source for Sequence B; nothing here sends,
seeds production or enrolls anyone. Slots #1-9 carry the owner-approved
words exactly; #10 is pending (no article or copy approved); #11-27 are
calendar labels only and can never execute.

Timing is from the run's immutable anchor (the FIRST successful estimate
send; a re-quote never moves it). #1/#2 count from the later of that send
and the end of a full walkthrough. #5 counts from the ACTUAL #4 send.

Offer wording only ever comes from the active promotion's approved clauses
([offer:<key>], services/promotions.py); with no eligible promotion the
no-offer variant is used, never a stale or invented offer.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

from services import contact_hours as hours
from services.followup_copy import Rendered, render

BLUEPRINT_VERSION = "sterling-b-2026-12-05.v1"
SEQUENCE_NAME = "Sterling Sequence B - post-estimate (2026-12-05)"

# Clause keys a promotion must approve, one per place an offer is spoken.
OFFER_CLAUSE_KEYS = ("vm_initial", "s7_call", "s7_vm", "s7_backup", "s9_sms")


@dataclass(frozen=True)
class Variant:
    key: str
    channel: str                  # sms | mms | email | call_script | voicemail | backup_sms
    body: str
    when: str                     # plain words for the owner screen
    subject: str = ""
    asset: str = ""               # an asset key from ASSETS the touch needs
    approved: bool = True         # False = proposed wording, waiting on the owner
    uses_offer: bool = False


@dataclass(frozen=True)
class Slot:
    number: int
    day: str
    purpose: str
    kind: str                     # sms | mms | email | call_task
    status: str                   # approved | pending | placeholder
    offset: Optional[timedelta] = None      # from the anchor
    after_slot: Optional[int] = None        # timed from another slot's actual send
    after: Optional[timedelta] = None
    from_walkthrough: bool = False          # later of send and walkthrough end
    reminder: Optional[timedelta] = None    # manual calls: nudge the VA
    grace: Optional[timedelta] = None       # manual calls: backup text if never attempted
    variants: tuple[Variant, ...] = ()
    notes: str = ""

    @property
    def executable(self) -> bool:
        return self.status == "approved"


# Assets the approved touches need (handoff §8). `ready` stays False until a
# real hosted file with recorded permission exists; a touch needing a
# missing asset uses its text fallback or waits, never a placeholder.
ASSETS: dict[str, dict] = {
    "owner_portrait": {"file": "sterling_owner_email_portrait.jpg", "for": "#4",
                       "needs": "ready: approved by Alan 2026-12-05, served at /team/sterling_owner_email_portrait.jpg"},
    # The graphic Alan picked for #5 (2026-12-05), resized to 891x1100 for MMS,
    # nothing else changed. Featured customer: Majdi Radaideh (lead
    # dfbb07b4…, 77024 Houston, deposit paid 2026-10-24). Stays NOT ready
    # until the Google review itself (wording, 5 stars) is checked. His OK to
    # be featured: confirmed by Alan 2026-12-05. Badge row to be confirmed.
    "testimonial_graphic": {"file": "sterling_testimonial_2026-12-05.jpg", "for": "#5",
                            "path": "/followups/sterling_testimonial_2026-12-05.jpg",
                            "version": "2026-12-05.v1", "bytes": 297_892, "format": "image/jpeg 891x1100",
                            "sha256": "b5cb50cd734b6df452f4ea3216d2f1fc70632fc7d6410b757f7260ae2dbfc025",
                            "owner_picked": "Alan 2026-12-05",
                            "review_verified": False, "permission": "OK to feature him: confirmed by Alan 2026-12-05",
                            "needs": "graphic picked by Alan 2026-12-05; still needs the Google review link "
                                     "(exact wording + 5 stars); his OK confirmed by Alan 2026-12-05"},
    "process_video": {"file": "Sterling-VSL-V1.mp4", "for": "#6",
                      "needs": "a live Sterling landing page URL, rights and audio confirmed"},
    "backyard_photo": {"file": "Screenshot 2026-12-05 at 2.13.43 PM.png", "for": "#8",
                       "needs": "permission confirmed, compressed for MMS"},
    "project_photos": {"file": "Content Piggy Bank (approved before/after jobs)", "for": "#3",
                       "needs": "approved jobs with age bracket; until then #3 uses its text versions"},
}

M = timedelta(minutes=1)
H = timedelta(hours=1)
D = timedelta(days=1)

# ── Before the sequence (not counted as #1) ──────────────────────────────
PRE_SEQUENCE: tuple[Variant, ...] = (
    Variant("initial_voicemail", "voicemail",
            "Hey [first_name], it's [agent] with Sterling Fence Staining! I just finished putting together your "
            "personalized estimate with three different packages for you to choose from. [offer:vm_initial] "
            "I'm going to send that over so you can take a look whenever you get a chance. Hope you're having a great day!",
            "Missed first call, active offer", uses_offer=True),
    Variant("initial_voicemail_no_offer", "voicemail",
            "Hey [first_name], it's [agent] with Sterling Fence Staining! I just finished putting together your "
            "personalized estimate with three different packages for you to choose from. "
            "I'm going to send that over so you can take a look whenever you get a chance. Hope you're having a great day!",
            "Missed first call, no active offer (promotion sentence left out)"),
    Variant("estimate_delivery_sms", "sms",
            "Here it is! I included our three fence staining packages for you to compare: Essential, Signature and Legacy. "
            "Your personalized estimate: [estimate_link]",
            "Estimate delivery text (proposed, not finally approved)", approved=False),
)

SLOTS: tuple[Slot, ...] = (
    Slot(1, "Day 0 +5 min", "Gratitude", "sms", "approved", offset=5 * M, from_walkthrough=True,
         notes="No offer, no link, no question.",
         variants=(
             Variant("walkthrough", "sms",
                     "Hey [first_name]! It was great speaking with you today. Just wanted to thank you for your time "
                     "and for considering Sterling for your fence staining project!",
                     "Full walkthrough"),
             Variant("no_walkthrough", "sms",
                     "Hey [first_name]! Just wanted to thank you for reaching out and considering Sterling for your "
                     "fence staining project. We really appreciate it!",
                     "Missed, voicemail or busy (no walkthrough)"),
         )),
    Slot(2, "Day 0 +60 min", "Customer assistance", "call_task", "approved", offset=60 * M, from_walkthrough=True,
         reminder=15 * M, grace=30 * M,
         notes="Help, not a close. Reminder 15 min after due; backup text 30 min after due if never attempted.",
         variants=(
             Variant("walkthrough_call", "call_script",
                     "Hey [first_name]! It's [agent] with Sterling. I just wanted to make sure I didn't miss anything "
                     "when we went over your estimate earlier. Was there anything else I could have explained better?",
                     "Full walkthrough: call"),
             Variant("walkthrough_vm", "voicemail",
                     "Hey [first_name], it's [agent] with Sterling. Just wanted to make sure I covered everything for "
                     "you earlier today. If you have any questions, I'm happy to help. Have a great day!",
                     "Full walkthrough: voicemail"),
             Variant("walkthrough_backup", "backup_sms",
                     "Hey [first_name]! Just wanted to make sure we covered everything when we went over your estimate "
                     "earlier. Was there anything we missed or anything I could clarify for you?",
                     "Full walkthrough: backup text"),
             Variant("no_walkthrough_call", "call_script",
                     "Hey [first_name]! It's [agent] with Sterling. I just wanted to make sure you received your "
                     "personalized estimate and see if you had any questions about the three packages we included.",
                     "No walkthrough: call"),
             Variant("no_walkthrough_vm", "voicemail",
                     "Hey [first_name], it's [agent] with Sterling. Just wanted to make sure your estimate came through "
                     "properly. If you have any questions, I'm happy to help. Have a great day!",
                     "No walkthrough: voicemail"),
             Variant("no_walkthrough_backup", "backup_sms",
                     "Hey [first_name]! Just wanted to make sure your personalized estimate came through properly. "
                     "If you have any questions about the three packages, we're happy to help!",
                     "No walkthrough: backup text"),
         )),
    Slot(3, "Day 1 +24h", "Great idea", "sms", "approved", offset=24 * H,
         notes="Color explanation read from the call AND later conversation (yes / no / unknown). "
               "Photo only from approved matched jobs (fence age bracket first).",
         variants=(
             Variant("color_education", "sms",
                     "Hey [first_name]! I have a great idea that could make choosing your fence stain a lot easier. "
                     "Instead of picking a color beforehand, we can show you different stain samples directly on your "
                     "fence after it's been cleaned. That way, you can see exactly how they look before deciding!",
                     "Color on the cleaned fence NOT explained, or unknown (includes no walkthrough)"),
             Variant("matched_project", "mms",
                     "Hey [first_name]! I have a great idea for your fence. Here's another fence around the same age as "
                     "yours that we recently completed in [verified_project_city]. Thought this would give you some "
                     "inspiration for your own backyard!",
                     "Explained, and an approved job of the same fence age exists", asset="project_photos"),
             Variant("finish_fallback", "sms",
                     "Hey [first_name]! I have a great idea for your fence. When comparing different finishes, consider "
                     "how much of the natural wood grain you'd like to keep visible. That can make choosing the right "
                     "finish a lot easier!",
                     "Explained, but no matched photo (or age unknown)"),
         )),
    Slot(4, "Day 2 +48h", "Owner's personal letter", "email", "approved", offset=48 * H,
         notes="Email first. Text only when there is no usable permitted email or a CONFIRMED failure "
               "(never on pending, unknown, timeout, no open or no reply). No link, no offer, no CTA.",
         variants=(
             Variant("email", "email",
                     "Hey [first_name],\n\n"
                     "One thing that's really important to me at Sterling is making sure homeowners understand exactly "
                     "what they're paying for.\n\n"
                     "Fence staining isn't just about changing the color of your fence. The preparation, the application "
                     "and the attention to detail are what make the difference in the finished product.\n\n"
                     "Whether you choose us or another company, I encourage you to pay close attention to those things "
                     "when comparing your options.\n\n"
                     "That's something I take great pride in here at Sterling.\n\n"
                     "[owner_portrait]\n\n"
                     "Alan\nOwner | Sterling Fence Staining",
                     "Usable, permitted email", subject="A personal note from Sterling", asset="owner_portrait"),
             Variant("text_backup", "mms",
                     "Hey [first_name]! Alan here, the owner of Sterling Fence Staining. One thing I take great pride in "
                     "is making sure every fence we work on receives the proper preparation and attention to detail it "
                     "deserves. Just wanted to personally thank you for considering our team!",
                     "No usable email, or a confirmed email failure (portrait by MMS; plain text if no portrait)",
                     asset="owner_portrait"),
         )),
    Slot(5, "Day 2, 3h after #4", "Testimonial", "mms", "approved", after_slot=4, after=3 * H,
         notes="Timed from the ACTUAL #4 send. If #4 moved, #5 follows it; no burst near closing.",
         variants=(
             Variant("testimonial", "mms",
                     "Hey [first_name]! I wanted to share something with you. Here's what one of our Houston customers "
                     "had to say about their experience with Sterling!",
                     "Final testimonial graphic ready", asset="testimonial_graphic"),
             Variant("review_text", "sms",
                     "Hey [first_name]! I wanted to share something with you. Here's what one of our Houston customers "
                     "had to say about their experience with Sterling!\n\n"
                     "\"The quality of the staining is absolutely outstanding—our fence looks flawless and has "
                     "completely transformed the look of our yard.\"",
                     "Graphic unavailable or failed: the exact review as text"),
         )),
    Slot(6, "Day 3 +72h", "Process video", "sms", "approved", offset=72 * H,
         notes="Only with a verified live Sterling video page. No dead link, never claims it was watched. "
               "Owner-approved no-video text does not exist yet: without a link the step waits.",
         variants=(
             Variant("video_link", "sms",
                     "Hey [first_name]! I wanted to give you a quick behind-the-scenes look at what goes into restoring "
                     "a fence here at Sterling!\n\n[video_url]",
                     "Verified video page live", asset="process_video"),
         )),
    Slot(7, "Day 4 +96h", "Project timing + active promotion", "call_task", "approved", offset=96 * H,
         reminder=60 * M, grace=120 * M,
         notes="Owner set the grace to 2 hours. Offer resolved right before the call/voicemail/text. "
               "If timing is already known, acknowledge it instead of asking again.",
         variants=(
             Variant("call", "call_script",
                     "Hey [first_name]! It's [agent] with Sterling Fence Staining. I wanted to get a better idea of the "
                     "timeframe you had in mind for your fence project.\n\n"
                     "Were you hoping to get it taken care of this month, or were you thinking a little further down "
                     "the road?",
                     "Call, no active offer"),
             Variant("call_offer", "call_script",
                     "Hey [first_name]! It's [agent] with Sterling Fence Staining. I wanted to get a better idea of the "
                     "timeframe you had in mind for your fence project.\n\n"
                     "Were you hoping to get it taken care of this month, or were you thinking a little further down "
                     "the road?\n\n[offer:s7_call]",
                     "Call, active offer", uses_offer=True),
             Variant("vm_offer", "voicemail",
                     "Hey [first_name], it's [agent] with Sterling Fence Staining! Just wanted to get a better idea of "
                     "your plans for your fence and remind you that [offer:s7_vm] Hope you're having a great day!",
                     "Voicemail, active offer", uses_offer=True),
             Variant("vm_no_offer", "voicemail",
                     "Hey [first_name], it's [agent] with Sterling Fence Staining! I just wanted to get a better idea of "
                     "the timeframe you had in mind for your fence project. Whenever you get a chance, feel free to give "
                     "us a quick call or text. Hope you're having a great day!",
                     "Voicemail, no active offer (proposed natural fallback)"),
             Variant("backup_offer", "backup_sms",
                     "Hey [first_name]! Were you hoping to get your fence stained sometime this month or a little "
                     "further down the road? [offer:s7_backup]",
                     "Backup text, active offer", uses_offer=True),
             Variant("backup_no_offer", "backup_sms",
                     "Hey [first_name]! Quick question — were you hoping to get your fence stained sometime this month, "
                     "or were you thinking a little further down the road?",
                     "Backup text, no active offer"),
         )),
    Slot(8, "Day 5 +120h", "Thinking of you", "mms", "approved", offset=120 * H,
         notes="Same photo for everyone. [city] is the customer's city, never the pictured job's. "
               "Days 6-9: no scheduled touches.",
         variants=(
             Variant("photo", "mms",
                     "Hey [first_name]! Thought I'd share a little inspiration for your backyard in [city]. It's amazing "
                     "how much of a difference a freshly stained fence can make to the entire property!",
                     "Backyard photo ready (\"in [city]\" left out when the city is unknown)", asset="backyard_photo"),
             Variant("text_only", "sms",
                     "Hey [first_name]! Thought I'd share a little inspiration for your backyard in [city]. It's amazing "
                     "how much of a difference a freshly stained fence can make to the entire property!",
                     "Photo unavailable: same words, needs owner review before use", approved=False),
         )),
    Slot(9, "Day 10", "Seasonal invitation", "sms", "approved", offset=10 * D,
         notes="Invitation to a real offer, never an invented event. Replies go to the VA.",
         variants=(
             Variant("offer", "sms", "Hey [first_name]! [offer:s9_sms] Would you be interested?",
                     "Active eligible offer", uses_offer=True),
             Variant("no_offer", "sms",
                     "Hey [first_name]! Would you be interested in seeing our upcoming available dates for your fence project?",
                     "No active offer (proposed; owner to confirm before launch)", approved=False),
         )),
    Slot(10, "Day 14", "Informational link: protect your investment", "sms", "pending", offset=14 * D,
         notes="NOT APPROVED. No article or URL exists. Never USDA, Lowe's, Canadian Wood Council or Angi.",
         variants=(
             Variant("draft", "sms",
                     "Hey [first_name]! Something we always encourage homeowners to consider is the cost of maintaining "
                     "their existing fence compared to replacing it. We put together a quick article explaining why it's "
                     "worth protecting your investment. Thought you might find it helpful!\n\n[verified_article_url]",
                     "Draft text only", approved=False),
         )),
) + tuple(
    Slot(n, f"Day {d}", label, "", "placeholder", offset=d * D,
         notes="Calendar label from the original plan. Not a script; never runs.")
    for n, d, label in (
        (11, 21, "Video email"), (12, 30, "Offer"), (13, 40, "Thought of you"), (14, 50, "Special"),
        (15, 60, "Personal visit / offer (remote adaptation TBD)"), (16, 75, "Photo/mockup"),
        (17, 90, "Management call"), (18, 100, "Gift"), (19, 120, "Personal visit (remote adaptation TBD)"),
        (20, 150, "Offer"), (21, 180, "Information"), (22, 210, "New information"),
        (23, 240, "Apology/feedback"), (24, 270, "Gift"), (25, 300, "Influence"),
        (26, 330, "Testimonial request (adapted for unsold; never a fake review)"), (27, 365, "Anniversary call"),
    )
)

BY_NUMBER = {s.number: s for s in SLOTS}


def slot(n: int) -> Slot:
    return BY_NUMBER[n]


def variant(n: int, key: str) -> Variant:
    for v in slot(n).variants:
        if v.key == key:
            return v
    raise KeyError(f"#{n} has no variant {key}")


# ── Choosing the wording (deterministic; AI may only answer yes/no/unknown) ──

@dataclass
class LeadFacts:
    """What is known about one project when a touch is due."""
    name: str = ""
    city: str = ""
    agent: str = ""
    walkthrough: bool = False
    color_explained: str = "unknown"        # yes | no | unknown
    project_match: Optional[dict] = None    # {"city": "...", "recent": bool} of an approved job
    email_usable: bool = True               # valid, permitted, not restricted
    email_failed: bool = False              # CONFIRMED terminal failure only
    assets_ready: dict = field(default_factory=dict)   # asset key -> bool
    video_url: str = ""
    article_url: str = ""


def choose(n: int, facts: LeadFacts, offer: Optional[dict]) -> list[Variant]:
    """The variant(s) a slot uses for these facts. For a call slot this is
    the call script, the voicemail and the backup text, in that order.
    `offer` is a promotion snapshot ({"clauses": {...}}) or None."""
    s = slot(n)
    clauses = (offer or {}).get("clauses") or {}

    def has(key: str) -> bool:
        return bool(clauses.get(key))

    if n == 1:
        return [variant(1, "walkthrough" if facts.walkthrough else "no_walkthrough")]
    if n == 2:
        p = "walkthrough" if facts.walkthrough else "no_walkthrough"
        return [variant(2, f"{p}_call"), variant(2, f"{p}_vm"), variant(2, f"{p}_backup")]
    if n == 3:
        if facts.color_explained != "yes":
            return [variant(3, "color_education")]
        if facts.project_match and facts.assets_ready.get("project_photos"):
            return [variant(3, "matched_project")]
        return [variant(3, "finish_fallback")]
    if n == 4:
        if facts.email_usable and not facts.email_failed:
            return [variant(4, "email")]
        return [variant(4, "text_backup")]
    if n == 5:
        return [variant(5, "testimonial" if facts.assets_ready.get("testimonial_graphic") else "review_text")]
    if n == 6:
        return [variant(6, "video_link")]
    if n == 7:
        call = variant(7, "call_offer") if has("s7_call") else variant(7, "call")
        vm = variant(7, "vm_offer") if has("s7_vm") else variant(7, "vm_no_offer")
        bk = variant(7, "backup_offer") if has("s7_backup") else variant(7, "backup_no_offer")
        return [call, vm, bk]
    if n == 8:
        return [variant(8, "photo" if facts.assets_ready.get("backyard_photo") else "text_only")]
    if n == 9:
        return [variant(9, "offer" if has("s9_sms") else "no_offer")]
    return list(s.variants)


@dataclass
class TouchPreview:
    variant: Variant
    rendered: Rendered
    send_kind: str                 # what would actually go out
    blocked: str = ""              # why it can't go out as things stand


def preview(n: int, facts: LeadFacts, offer: Optional[dict]) -> list[TouchPreview]:
    """Render the chosen wording and say whether it could go out today.
    Reads nothing, sends nothing."""
    s = slot(n)
    out: list[TouchPreview] = []
    clauses = (offer or {}).get("clauses") or {}
    if not s.executable:
        for v in s.variants:
            out.append(TouchPreview(v, Rendered(text=v.body), v.channel,
                                    blocked="not approved" if s.status == "pending" else "calendar label only"))
        return out
    for v in choose(n, facts, offer):
        values = {"first_name": facts.name, "city": facts.city, "agent": facts.agent,
                  "verified_project_city": (facts.project_match or {}).get("city", ""),
                  "video_url": facts.video_url, "verified_article_url": facts.article_url}
        body = v.body
        if v.key == "matched_project" and not (facts.project_match or {}).get("recent", True):
            body = body.replace("we recently completed", "we completed")   # truthful variant, owner review
        send_kind = v.channel
        blocked = ""
        if v.key == "email":
            body = body.replace("[owner_portrait]\n\n", "").replace("[owner_portrait]", "")
        if v.key == "text_backup" and not facts.assets_ready.get("owner_portrait"):
            send_kind = "sms"
        rendered = render(body, values, clauses, channel=send_kind)
        if rendered.blocked:
            blocked = rendered.blocked
        elif not v.approved:
            blocked = "wording not approved yet"
        elif v.asset and send_kind in ("mms", "email") and not facts.assets_ready.get(v.asset):
            blocked = f"asset not ready: {v.asset}"
        out.append(TouchPreview(v, rendered, send_kind, blocked))
    return out


# ── Timing ───────────────────────────────────────────────────────────────

def due_at(n: int, anchor: datetime, *, walkthrough_end: Optional[datetime] = None,
           actual: Optional[dict] = None) -> Optional[datetime]:
    """When slot n is due (UTC), already moved into the approved hours.
    `actual` maps slot number -> the actual send time of an earlier slot
    (#5 follows the real #4). None = can't be timed yet."""
    s = slot(n)
    if anchor.tzinfo is None:
        anchor = anchor.replace(tzinfo=timezone.utc)
    if s.after_slot is not None:
        prev = (actual or {}).get(s.after_slot)
        if prev is None:
            prev = due_at(s.after_slot, anchor, walkthrough_end=walkthrough_end, actual=actual)
        if prev is None:
            return None
        raw = prev + (s.after or timedelta(0))
    else:
        base = anchor
        if s.from_walkthrough and walkthrough_end is not None:
            we = walkthrough_end if walkthrough_end.tzinfo else walkthrough_end.replace(tzinfo=timezone.utc)
            base = max(anchor, we)
        raw = base + (s.offset or timedelta(0))
    if s.kind == "call_task":
        return hours.call_slot(raw, s.grace or timedelta(0))
    return hours.next_open(raw)


def schedule(anchor: datetime, *, walkthrough_end: Optional[datetime] = None) -> list[dict]:
    """Planned due time of every slot, for the preview screen."""
    rows = []
    for s in SLOTS:
        d = due_at(s.number, anchor, walkthrough_end=walkthrough_end)
        rows.append({"number": s.number, "due_at": d.isoformat() if d else "", "due_local": hours.describe(d)})
    return rows


def validate() -> list[str]:
    """Problems in the blueprint itself (run by the tests)."""
    errs: list[str] = []
    nums = [s.number for s in SLOTS]
    if nums != list(range(1, 28)):
        errs.append("slots must be #1..#27 in order")
    for s in SLOTS:
        if s.status == "approved" and not s.variants:
            errs.append(f"#{s.number} approved without copy")
        if s.status == "placeholder" and s.variants:
            errs.append(f"#{s.number} placeholder must carry no copy")
        if s.kind == "call_task" and (s.reminder is None or s.grace is None):
            errs.append(f"#{s.number} call without reminder/grace")
        for v in s.variants:
            if v.uses_offer != ("[offer:" in v.body):
                errs.append(f"#{s.number}/{v.key} uses_offer mismatch")
            import re as _re
            for k in _re.findall(r"\[offer:([a-z0-9_]+)\]", v.body):
                if k not in OFFER_CLAUSE_KEYS:
                    errs.append(f"#{s.number}/{v.key} unknown offer clause {k}")
            if v.asset and v.asset not in ASSETS:
                errs.append(f"#{s.number}/{v.key} unknown asset {v.asset}")
    return errs
