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
                "If they told us not to call (at work, away), only the text goes.",
                "No email on file: ask for it at the end of the call (\"could I get your email so we have it on "
                "file?\"). The voicemail and the backup text ask for it too. We have their email: say nothing "
                "about it."]},
    3: {"what": "A \"great idea\" text with one finished fence photo, the next day.",
        "how": ["Sent automatically.",
                "The photo is the AFTER picture of a real finished job from the approved piggy bank. The words say "
                "THAT job's real town and the day we finished it (\"last Tuesday in League City\"), counted from "
                "the day the text goes out.",
                "A job is only used when we know its town and its finish day, and its after photo was taken the "
                "day the job was marked finished. Otherwise it's skipped.",
                "AI reads all their calls and texts and makes a sensible guess at the fence's age (\"probably 7 "
                "or 8\" = 8, \"we put it in in 2020\" = about 6, the oldest side when sides differ). Finished "
                "jobs get the same read from their own customer's calls.",
                "When their fence and a finished job are about the same age, the text says the job's age "
                "(\"Here's an 8-year-old fence we finished last Tuesday in League City\"). Otherwise it says no "
                "age at all (\"We finished this one last Tuesday in League City\").",
                "Asking the age on the call (\"how old is the fence?\") is what makes the age version possible.",
                "No checked job photo at all: a short text asking if they'd like a few pictures."]},
    4: {"what": "A personal email from Alan, on day 2.",
        "how": ["Sent automatically, from Alan, with his photo.",
                "No email on file, or the email fails: they get a short text from Alan instead.",
                "No link, no offer, no ask."]},
    5: {"what": "A customer review, 3 hours after Alan's email.",
        "how": ["Sent automatically: a real Houston customer's review."]},
    6: {"what": "A 30-second video of how we restore a fence, on day 3.",
        "how": ["Sent automatically, with the video link.",
                "If the video page isn't live, this one waits."]},
    7: {"what": "Klarna — Pay in 4 + FREE Second Coat: a picture text from Alan, on day 4.",
        "how": ["Sent automatically. You don't call anyone for this one: there is no call task.",
                "One picture text: Alan's Klarna picture and his words, with their own estimate link. "
                "It says the free second coat deadline that their estimate shows that day.",
                "If no free second coat is running, their estimate price has ended, there's no estimate, or "
                "they already booked, it's skipped (it shows on their timeline) and the next follow-ups carry on.",
                "If they ask about Klarna: they pick their package on the estimate and tap the pink Klarna "
                "button. Klarna decides who is approved and which plans they see (4 payments or monthly). "
                "The $250 deposit can't be paid with Klarna."]},
    8: {"what": "A fun photo text: the \"fence inspector\" dog, on day 5.",
        "how": ["Sent automatically. Same photo for everyone.",
                "No question, no offer. Days 6 to 9 have nothing."]},
    9: {"what": "Saving you time and guesswork: a picture of Alan with stain samples, day 10 at 10 AM.",
        "how": ["Sent automatically, all year, offer or no offer. Not a pitch: no ask, no discount.",
                "We bring the samples to the cleaning appointment they book. Never a separate trip just for "
                "samples; they pick the color at or after the cleaning, before staining.",
                "If the photo isn't on the site, the same words go without the picture.",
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

# When each one happens, in plain words (the blueprint's "Day 3 +72h" is
# written for the owner's screen).
WHEN = {1: "5 minutes after the estimate goes out", 2: "1 hour after the estimate",
        3: "Day 1: the day after the estimate", 4: "Day 2 after the estimate",
        5: "Day 2, 3 hours after Alan's email", 6: "Day 3 after the estimate",
        7: "Day 4, any time that day", 8: "Day 5 after the estimate",
        9: "Day 10 at 10 AM", 10: "Day 14 at 10 AM", 11: "Day 21 at 10 AM",
        12: "Day 30, any time that day"}

CHANNEL = {"sms": "Text", "mms": "Picture text", "email": "Email", "call_script": "What to say on the call",
           "voicemail": "Voicemail", "backup_sms": "Backup text"}

# Placeholders shown the way a VA reads them.
_FILL = (
    ("[first_name]", "[their name]"), ("[agent]", "[your name]"),
    ("[verified_project_city]", "[town of that job]"), ("[relative_finish_day]", "[last Tuesday]"),
    ("[project_age_fence]", "[an 8-year-old fence]"),
    ("[video_url]", f"{bp.SITE}/difference"),
    ("[verified_article_url]", (bp.ASSETS.get("article_protect_investment") or {}).get("url", "(article link)")),
    ("[owner_portrait]", "(Alan's photo)"),
)

# Which case each wording is for, in a VA's words. Empty = the only case,
# so the screen shows just the channel. Grouped by case on the screen.
_CASE = {
    (1, "walkthrough"): "We went over the packages with them on a call",
    (1, "no_walkthrough"): "Nobody went over the packages with them",
    (2, "walkthrough_call"): "We went over the packages with them on a call",
    (2, "walkthrough_vm"): "We went over the packages with them on a call",
    (2, "walkthrough_backup"): "We went over the packages with them on a call",
    (2, "no_walkthrough_call"): "Nobody went over the packages with them",
    (2, "no_walkthrough_vm"): "Nobody went over the packages with them",
    (2, "no_walkthrough_backup"): "Nobody went over the packages with them",
    (3, "age_match"): "From their calls and texts, their fence is about the same age as a finished job",
    (3, "age_match_new"): "Same, both fences only months old",
    (3, "project"): "Their fence age unknown, or no finished job close to it",
    (3, "text_only"): "No checked job photo at all",
    (4, "email"): "They have an email on file",
    (4, "text_backup"): "No email on file, or the email failed",
    (5, "testimonial"): "We have the review picture",
    (5, "review_text"): "No picture, so the review goes as text",
    (9, "samples"): "We have the stain-samples photo",
    (9, "text_only"): "No photo, so the same words go as text",
}


def _fill(text: str) -> str:
    text = bp.anniversary(text, 30)          # the guide reads the real 30th day
    for k, v in _FILL:
        text = text.replace(k, v)
    return text.strip()


def _shown(slot, v) -> bool:
    if not v.approved or v.asset == "owner_video":
        return False                         # proposed wording, or the held video email
    if slot.number == 12 and v.uses_offer:
        return False                         # no running offer has #12 call words yet
    return True


def _media(asset: str, db) -> list[dict]:
    """The real picture, video or link that goes with the words (Alan
    2026-12-10: "make sure the video and the picture actually shows, so the
    VA can see what goes out"). #3's picture is picked per customer from the
    approved piggy bank, so the guide shows up to two approved examples."""
    if not asset:
        return []
    if asset == "project_photos":
        if db is None:
            return []
        try:
            from services import project_examples as pe
            out = []
            # one build per request, not one per wording (the track was slow)
            info = getattr(db, "info", None)
            pool = info.get("_great_idea_pool") if isinstance(info, dict) else None
            if pool is None:
                pool = pe.great_idea_pool(db, ai_budget=0)
                if isinstance(info, dict):
                    info["_great_idea_pool"] = pool
            for j in [j for j in pool if not j["skipped"]][:2]:
                ref = j["photo_ref"]
                url = ref if ref.startswith("https://") else (
                    f"/api/public/example-photo/{ref[len(pe.JOB_PHOTO):]}.jpg" if ref.startswith(pe.JOB_PHOTO) else "")
                if url:
                    age = j["age"]
                    y = j["age_at_finish"]
                    said = ("age not known yet" if y is None else "new fence" if y < 1
                            else f"about {int(round(y))} years old")
                    out.append({"type": "image", "url": url,
                                "label": f"Example: finished {j['relative_day']} in {j['city']} ({said})"})
            return out or [{"type": "missing", "label": "finished fence photo",
                            "note": "No approved job with a checked photo, town and finish day, so the plain text version goes."}]
        except Exception:  # noqa: BLE001  (the guide never breaks the track)
            return []
    return bp._media(asset)


def guide(number: int, db=None) -> dict | None:
    """{what, how, when, messages: [{case, channel, kind, subject, text, media}]}
    for 1-12, else None. `media` = [{type: image|video|link|missing, url, poster,
    page, label, source, note}], the real thing the customer gets."""
    if number > GUIDE_UP_TO or number not in GUIDE:
        return None
    slot = next((s for s in bp.SLOTS if s.number == number), None)
    if slot is None:
        return None
    msgs = [{"case": _CASE.get((number, v.key), ""), "channel": v.channel,
             "kind": CHANNEL.get(v.channel, v.channel), "subject": _fill(v.subject or ""),
             "text": _fill(v.body), "media": _media(v.asset, db)} for v in slot.variants if _shown(slot, v)]
    return {**GUIDE[number], "when": WHEN.get(number, slot.day), "messages": msgs}
