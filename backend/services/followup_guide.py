"""The VA's guide to each follow-up (Alan 2026-12-10): tap a follow-up on the
Sales board's Follow-up track and see, in plain words, what happens on it
and the exact words that go out or get said.

Follow-ups 1-12 only for now (13-27 come later). The words come straight
from services/sequence_b_blueprint.py, the same approved copy the engine
sends, so this guide can never say something the customer doesn't get.
Only the short "what" and "how" lines are written here. Read-only.
"""
from __future__ import annotations

from services import sequence_b_blueprint as bp

GUIDE_UP_TO = 12

# What it is in one line, and how it works in a few short lines a VA can
# follow. Plain words, no system terms.
GUIDE: dict[int, dict] = {
    1: {"what": "A thank-you text, 5 minutes after the estimate goes out.",
        "how": ["Sent automatically. You don't do anything.",
                "If someone went over the packages with them on a call, they get the first text. "
                "If not, they get the second.",
                "No offer, no link, no question. Just thank you."]},
    2: {"what": "A short help call, 1 hour after the estimate.",
        "how": ["The call goes to whoever went over the packages with them. If nobody did, Lilly makes it.",
                "You have 2 hours (open hours only) to call. After 30 minutes with no call, everyone who makes "
                "calls gets a reminder, and anyone can make it.",
                "This is help, not a close. Just make sure they got it and ask if they have questions.",
                "No answer: leave the voicemail. Nobody called within the 2 hours: the backup text goes out "
                "on its own.",
                "If they told us not to call (at work, away), only the text goes."]},
    3: {"what": "A \"great idea\" text, the next day.",
        "how": ["Sent automatically.",
                "When we have a finished job photo, they get a picture of a fence like theirs plus the line "
                "about color samples. If not, they get the plain color samples text."]},
    4: {"what": "A personal email from Alan, on day 2.",
        "how": ["Sent automatically, from Alan, with his photo.",
                "No email on file, or the email fails: they get a short text from Alan instead.",
                "No link, no offer, no ask."]},
    5: {"what": "A customer review, 3 hours after Alan's email.",
        "how": ["Sent automatically: a real Houston customer's review."]},
    6: {"what": "A 30-second video of how we restore a fence, on day 3.",
        "how": ["Sent automatically, with the video link.",
                "If the video page isn't live, this one waits."]},
    7: {"what": "A call to ask if they watched the video, on day 4 (Lilly, all day).",
        "how": ["Lilly gets the task when we open and has the whole day to call.",
                "Only ask about the video. Nothing else: no timing question, no offer.",
                "No answer: leave the voicemail. Never reached them that day: the backup text goes out "
                "15 minutes before we close.",
                "If the video text never went out, this call is skipped."]},
    8: {"what": "A fun photo text: the \"fence inspector\" dog, on day 5.",
        "how": ["Sent automatically. Same photo for everyone.",
                "No question, no offer. Days 6 to 9 have nothing."]},
    9: {"what": "A heads-up about the offer running that day, day 10 at 10 AM.",
        "how": ["Sent automatically. It's a friendly heads-up, not a pitch.",
                "The offer line is whatever offer is running that day (Christmas through Dec 21, New Year's "
                "Dec 22 to 31).",
                "No offer running that day: nothing is sent.",
                "If they reply, Amy or Lilly answers."]},
    10: {"what": "A helpful article about protecting outdoor wood, day 14 at 10 AM.",
         "how": ["Sent automatically: a This Old House article, not our page.",
                 "No pitch, no ask. Just something useful."]},
    11: {"what": "A thank-you email from Alan, day 21 at 10 AM.",
         "how": ["Sent automatically. It only says thank you.",
                 "No ask, no offer. No email on file: skipped."]},
    12: {"what": "The one-month check-in call, on day 30 (Lilly, all day).",
         "how": ["Lilly gets the task when we open and has the whole day to call.",
                 "It's friendly and thank-you first. \"No\", \"not now\" or \"we hired someone\" are all "
                 "good answers.",
                 "Read the opening, then stop and listen. Use only the part of the script that fits what "
                 "they say.",
                 "No answer: leave the voicemail. No answer and no voicemail: the backup text goes right away. "
                 "Never called: the backup text goes 15 minutes before we close.",
                 "Write down what they said. If they ask us to stop, stop."]},
}

CHANNEL = {"sms": "Text", "mms": "Picture text", "email": "Email", "call_script": "What to say on the call",
           "voicemail": "Voicemail", "backup_sms": "Backup text"}

# Placeholders shown the way a VA reads them.
_FILL = (
    ("[first_name]", "[their name]"), ("[agent]", "[your name]"),
    ("[verified_project_city]", "[town]"), ("[video_url]", "(video link)"),
    ("[verified_article_url]", "(article link)"), ("[owner_portrait]", "(Alan's photo)"),
    ("[offer:s9_sms]", "[the offer running that day]"),
)

# Short labels where the blueprint's own note is written for Alan.
_LABEL = {
    (1, "walkthrough"): "We went over the packages with them",
    (1, "no_walkthrough"): "Nobody went over the packages with them",
    (2, "walkthrough_call"): "We went over the packages: call",
    (2, "walkthrough_vm"): "We went over the packages: voicemail",
    (2, "walkthrough_backup"): "We went over the packages: backup text",
    (2, "no_walkthrough_call"): "Nobody went over the packages: call",
    (2, "no_walkthrough_vm"): "Nobody went over the packages: voicemail",
    (2, "no_walkthrough_backup"): "Nobody went over the packages: backup text",
    (3, "matched_project"): "With a photo of a fence like theirs",
    (3, "matched_any_age"): "With a photo of a recent fence",
    (3, "color_education"): "No photo yet",
    (4, "email"): "Email",
    (4, "text_backup"): "No email: text instead",
    (5, "testimonial"): "With the review picture",
    (5, "review_text"): "No picture: the review as text",
    (6, "video_link"): "Text",
    (7, "call"): "Call", (7, "voicemail"): "Voicemail", (7, "backup"): "Backup text",
    (8, "inspector"): "Picture text",
    (9, "offer"): "Text",
    (10, "article"): "Text",
    (11, "personal_email"): "Email (subject: Just wanted to say thank you)",
    (12, "call"): "Call", (12, "voicemail"): "Voicemail", (12, "backup"): "Backup text",
}


def _fill(text: str) -> str:
    text = bp.anniversary(text, 30)          # the guide reads the real 30th day
    for k, v in _FILL:
        text = text.replace(k, v)
    return text.strip()


def _shown(slot, v) -> bool:
    if not v.approved or v.asset == "owner_video":
        return False                         # proposed wording, or the held video email
    if slot.number == 9 and v.key == "no_offer":
        return False                         # covered by the "how" lines
    if slot.number == 12 and v.uses_offer:
        return False                         # no running offer has #12 call words yet
    return True


def guide(number: int) -> dict | None:
    """{what, how, messages: [{label, kind, text}]} for follow-ups 1-12, else None."""
    if number > GUIDE_UP_TO or number not in GUIDE:
        return None
    slot = next((s for s in bp.SLOTS if s.number == number), None)
    if slot is None:
        return None
    msgs = [{"label": _LABEL.get((number, v.key), v.when), "kind": CHANNEL.get(v.channel, v.channel),
             "text": _fill(v.body)} for v in slot.variants if _shown(slot, v)]
    return {**GUIDE[number], "when": slot.day, "messages": msgs}
