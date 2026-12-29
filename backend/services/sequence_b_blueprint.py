"""Sterling Sequence B, owner blueprint of 2026-12-05 (the post-estimate
follow-ups). Source: Sterling-Sales-Follow-Up-Implementation-Handoff.md.

This file IS the approved copy, versioned. It replaces the 28-touch draft in
services/sequence_seed.py as the source for Sequence B; nothing here sends,
seeds production or enrolls anyone. All 27 slots carry the owner's words
exactly (briefs #1-17 and the #18-27 handoff, all 2026-12-05). #16, #23, #26
and #27 are pending; every other slot still waits on the asset or hold its
preview names.

ONE SOURCE (2026-12-09): the Follow-ups preview screen, the engine's saved
Sequence B steps (services/sequence_seed.py builds them from engine_steps())
and the engine's timing + wording at send time (services/followup_engine.py)
all read this file. Every saved step carries BLUEPRINT_VERSION and
fingerprint(); if the copy here changes and the saved steps were not
rebuilt, the engine blocks those steps ("blueprint_changed") instead of
sending an old copy. Change the words HERE, bump BLUEPRINT_VERSION, never
edit a copy somewhere else.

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
from services.followup_copy import Rendered, first_name, render

# Bump on every change to wording, timing, status or assets of a slot.
# v2 (2026-12-08/09): #7 Lilly's whole 4th day, #9 Day 10 10 AM, #10 This Old
# House article, #11 V3 owner video + video email, #12-27 latest drafts.
# v5 (2026-12-10): #3 is one picture text for everyone (owner: "everybody
# should get that"), color samples line added, picture from the same area first.
# v6 (2026-12-10): #5's written-out review uses a plain comma, not a long dash.
# v7 (2026-12-10): #6 says what the link is: "Here's a quick 30-second video:" (the video is 33 s).
# v8 (2026-12-10): #7 only asks whether they watched the video "we sent you yesterday" (no timing
#     question, no offer). The engine drops "yesterday" when #6 didn't really go out the day before.
# v9 (2026-12-10): #8 is option C, "the four-legged inspector" (Alan's own photo, no text-only version).
# v10 (2026-12-10): #9 is a friendly heads-up ("Just a little heads-up, ... Wanted to make sure you
#     knew about it!"), no question; skipped when no offer runs. Christmas -> New Year's on Dec 22.
# v11 (2026-12-10): #10 is wording A, "Here's a good article from This Old House about protecting outdoor
#     wood from the elements." (no repairs/replacements money angle).
# v12 (2026-12-10): #11 is the gratitude email (Option B), "Just wanted to say thank you"; the video
#     version's wording approved, the video held (its words ask what's holding them back).
# v13 (2026-12-10): #12 is the One-Month Anniversary Check-In: thank-you-first call with talking points,
#     offer only as an optional call talking point, one voicemail + one text for everyone.
# v14 (2026-12-10): Alan OK'd #12's voicemail and backup text.
# v15 (2026-12-10): #2 asks for their email at the end of the call, the voicemail and the backup text
#     when we have none on file ("could I get your email so we have it on file?"), Alan's words.
# v16 (2026-12-10): #9 is "Saving You Time & Guesswork": a picture text (Alan with the stain samples),
#     year-round, no offer, no ask. Same words as a plain text when the photo isn't on the site.
# v17 (2026-12-11): #1's no-walkthrough thank-you is Alan's new wording ("for taking the time to reach
#     out to us and for considering Sterling..."). The walkthrough version is unchanged.
# v18 (2026-12-12): #2 no longer asks for their email (Alan: "remove the ones that talk about asking
#     for an email"); the same call, voicemail and backup text whether or not we have one.
#     The callers say "It's [agent] with Sterling Fence Staining" (#2 call + voicemail, #12 backup text), not "with Sterling".
# v19 (2026-12-12): #1's walkthrough thank-you says "It was great speaking with you." with no day
#     (Alan: "just don't say today, yesterday or anything").
# v20 (2026-12-13): #3 is "I Have a Great Idea for Your Fence": the featured job's real town and real
#     finish day ("last Tuesday in League City"), fence ages read by AI from each whole conversation.
#     Version A (about the same age) says the job's age ("Here's an 8-year-old fence ..."); version B
#     says no age. No color samples text; no job at all = a short text-only ask.
# v21 (2026-12-14): #7 is no longer Lilly's "did you watch the video?" call. It is "Klarna — Pay in 4 +
#     FREE Second Coat": one automated picture text on Day 4 (96 hours after the estimate, the same
#     spacing as #8), Alan's approved words and his Klarna brush picture, the free second coat
#     deadline read at send time from the same source as the estimate countdown, and the customer's own
#     estimate link. No call task, no reminders, no voicemail, no backup text, no dependency on #6.
BLUEPRINT_VERSION = "sterling-b-2026-12-14.v21"
SEQUENCE_NAME = "Sterling Sequence B - post-estimate (2026-12-05)"

# Clause keys a promotion must approve, one per place an offer is spoken.
# #12 speaks an offer only in the call (owner 2026-12-10): no voicemail or text offer sentences.
# #9 no longer speaks an offer (owner 2026-12-10: "Saving You Time & Guesswork", year-round).
OFFER_CLAUSE_KEYS = ("vm_initial", "s12_call")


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
    at_local: Optional[tuple[int, int]] = None  # (hour, minute) Houston on the offset's calendar day
    call_day: bool = False                  # full-day call: opens at that calendar day's opening (#7, #12)
    assignee: str = ""                      # fixed caller (username); "" = the usual VA queue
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
    # dfbb07b4…, 77024 Houston, deposit paid 2026-10-24). Review wording,
    # 5 stars and his OK to be featured: all confirmed by Alan 2026-12-05.
    "testimonial_graphic": {"file": "sterling_testimonial_2026-12-05.jpg", "for": "#5",
                            "path": "/followups/sterling_testimonial_2026-12-05.jpg",
                            "version": "2026-12-05.v1", "bytes": 297_892, "format": "image/jpeg 891x1100",
                            "sha256": "b5cb50cd734b6df452f4ea3216d2f1fc70632fc7d6410b757f7260ae2dbfc025",
                            "owner_picked": "Alan 2026-12-05",
                            "review_verified": "matches his Google review, 5 stars: confirmed by Alan 2026-12-05", "permission": "OK to feature him: confirmed by Alan 2026-12-05",
                            "needs": "ready: picked, review and his OK confirmed by Alan 2026-12-05"},
    # Sterling-VSL-V2.mp4 unchanged (2026-12-10: the uniform edit, every crew
    # member in white coveralls and respirator; replaces V1. Checked: 32.7 s,
    # 1080x1920, 30 fps, H.264 + AAC 48 kHz, plays before it fully downloads). Served with the
    # page at /difference; preview image = the 16x9 thumbnail at 1200x675.
    # Follow-up #10 (owner + sales mentor, 2026-12-05): an independent article,
    # not a Sterling page. Checked 2026-12-05: public, no paywall or login,
    # no redirect, title "Exterior Wood Staining Made Simple - This Old House",
    # updated 2026-05-29; says staining prevents warping/splitting/cracking and
    # "will save money on repairs and replacements in the long run", and fences
    # every 3-5 years. Replace only with another owner-approved article.
    "article_protect_investment": {"file": "external link (This Old House)", "for": "#10",
                                   "publication": "This Old House",
                                   "title": "Exterior Wood Staining Made Simple",
                                   "url": "https://www.thisoldhouse.com/decking/exterior-wood-staining-made-simple",
                                   "version": "2026-12-05.v1", "owner_approved": "2026-12-05",
                                   "last_checked": "2026-12-05", "check": "ok",
                                   "needs": "ready: approved by Alan 2026-12-05; link checked before each send"},
    # Follow-up #11 video (owner brief 2026-12-08): Sterling-Day21-Owner-Message-V3.mp4,
    # unchanged. Real job-site footage of Alan, authorized cloned voice,
    # AI-assisted lip-sync, captions + branding already in. Checked locally
    # 2026-12-08: 20.37 s, H.264 1080x1920 30 fps + AAC, plays before it fully
    # downloads; local speech-to-text matches the approved script word for
    # word (the smaller model heard "hug" for "help" at ~17 s, the larger one
    # "help" at 99%). Gold "What's holding you back?" caption (~9-10 s) sits on
    # the fence with a dark outline: readable. Poster/thumbnail = a real frame
    # at 1.0 s (Alan's face, his likeness unaltered). NOT ready until Alan
    # listens to the whole video with sound, confirms the rights, and decides
    # the disclosure line, then the page is live and checked on phones.
    "owner_video": {"file": "Sterling-Day21-Owner-Message-V3.mp4", "for": "#11 (video version)",
                    "path": "/owner-message/sterling-owner-message-v3.mp4", "page": "/owner-message",
                    "version": "sterling-owner-message-v3", "bytes": 19_701_580, "duration_s": 20.37,
                    "format": "video/mp4 H.264+AAC 1080x1920 30fps",
                    "sha256": "7088f6f012f13cf468664fee2bfdfcf134c59d0fdeee09d8b82c3420ef7017dd",
                    "thumbnail": "/owner-message/email-thumbnail.jpg", "poster": "/owner-message/poster.jpg",
                    "provenance": "real footage of Alan on a Sterling job; voice = Alan's authorized clone; "
                                  "AI-assisted lip-sync; owner: Sterling Fence Staining",
                    "needs": "Alan, 2026-12-10: the video's words don't match the thank-you email (it says "
                             "'we genuinely want to earn your business... What's holding you back? Is it pricing, "
                             "timing... Just reply to this email'): a new thank-you video, or Alan OKs the mismatch. "
                             "Also: full listen with sound (lip-sync, the word 'help' at ~17 s), rights to the "
                             "footage + voice clone, crew member in the background OK, disclosure line decided; "
                             "then the page pushed and checked on an iPhone + Android, and the video email approved"},
    # Follow-up #13: one picture = a before and an after of the SAME job,
    # stacked or side by side, real photos (crop/resize only). 39 past jobs
    # have both (checked 2026-12-05); none approved for marketing yet.
    "transformation_day40": {"file": "not picked yet", "for": "#13",
                             "needs": "Alan picks one job's before + after (same job), its homeowner OK, then the "
                                      "stacked picture is made (crop/resize only) for his approval"},
    # Follow-up #14 (owner 2026-12-05): one real finished Sterling fence per
    # color, in text order. Picked 2026-12-05 from crew after-photos of jobs
    # recorded as that Valspar solid: Pine Bark = Stequita Jackson, Chocolate
    # Chip = Oscar Chavez, October Brown = Majdi Radaideh. Resized only
    # (1200 px, 175-338 KB), location data removed, served from
    # /followups/sterling_color_*_2026-12-05.jpg. Details in
    # inventory_upgrade.INVENTORY_UPGRADE_2026_12.
    "inventory_colors": {"file": "sterling_color_{pine_bark,chocolate_chip,october_brown}_2026-12-05.jpg",
                         "for": "#14",
                         "needs": "Alan approves the three photos (sent to him 2026-12-05) and the homeowners' OK"},
    # Days 180-365 pictures (owner handoff 2026-12-05): none made yet.
    "restore_vs_replace": {"file": "not made yet", "for": "#21",
                           "needs": "real comparable local restore + replace numbers (same length, height, sides, "
                                    "removal/gates/tax), real or clearly-labelled pictures, 'illustrative pricing; "
                                    "restoration requires a structurally sound fence', Alan's OK"},
    "still_here_photo": {"file": "not picked yet", "for": "#22",
                         "needs": "Alan picks one real finished Sterling backyard photo + homeowner OK; picture made "
                                  "for his approval"},
    "chocolate_boot": {"file": "not made yet", "for": "#24",
                       "needs": "a chocolate cowboy boot picture we're allowed to use, Sterling black/gold, Alan's OK"},
    "social_proof": {"file": "not made yet", "for": "#25",
                     "needs": "two real customer photos + real reviews with their OK (stars only as those reviews "
                              "show), Alan's OK"},
    "anniversary_graphic": {"file": "not made yet", "for": "#27 (proposed)",
                            "needs": "anniversary cake picture, Alan's OK of #27 first"},
    "process_video": {"file": "Sterling-VSL-V2.mp4", "for": "#6",
                      "path": "/difference/sterling-difference-v2.mp4", "page": "/difference",
                      "version": "sterling-vsl-v2", "bytes": 8_116_229, "duration_s": 32.7,
                      # 2026-12-14: the 22 MB 1080p original stalled before playing on
                      # phones (Alan); same edit re-encoded to 720p ~2 Mbps, fast-start.
                      "format": "video/mp4 H.264+AAC 720x1280 30fps",
                      "sha256": "485410a4f3ea22cb21be7b966cd3706bd34f989f66028729bcb485f05d524e58",
                      "thumbnail": "/difference/preview.jpg",
                      "needs": "page built 2026-12-05; goes live when pushed and checked on an iPhone and an "
                               "Android, then sequence_b_video_url is set. Crew in the clips and the voice "
                               "file's rights to be confirmed by Alan"},
    # Follow-up #8, option C "the four-legged inspector" (Alan 2026-12-10): Alan's own
    # photo of a dog at a fence, no words on the picture, same photo for everyone.
    # Ready only once the file is hosted (path + sha256) and Alan confirmed it's
    # his to use. No stock photo, no made-up picture.
    "fence_inspector_photo": {"file": "sterling_fence_inspector_2026-12-10.jpg", "for": "#8",
                              "path": "/followups/sterling_fence_inspector_2026-12-10.jpg",
                              "version": "2026-12-10.v1", "bytes": 446_358, "format": "image/jpeg 1000x1306",
                              "sha256": "4a2eaf13edef958877dccbeb4e542a85899fd7f8ff27d0470fbba9e4b56f8d6c",
                              "owner_picked": "Alan 2026-12-10 (pug in a fence window)",
                              "permission": "Sterling took it: confirmed by Alan 2026-12-10",
                              "needs": "live on the site once pushed"},
    # Follow-up #9 "Saving You Time & Guesswork" (Alan 2026-12-10): Alan smiling with a fan of
    # stain samples in front of a fence, no words on the picture, same photo for everyone.
    # Only resized (1458x1450 PNG -> 1000x995 JPEG); nothing cropped, nothing added.
    "stain_samples_photo": {"file": "sterling_stain_samples_2026-12-10.jpg", "for": "#9",
                            "path": "/followups/sterling_stain_samples_2026-12-10.jpg",
                            "version": "2026-12-10.v1", "bytes": 189_961, "format": "image/jpeg 1000x995",
                            "sha256": "7203c2c7f7c8e55a7f99f4772dcc191742029b8edc8b25d3616b516fdcd80465",
                            "owner_picked": "Alan 2026-12-10 (Alan with the stain samples)",
                            "permission": "Alan's own photo: supplied by Alan 2026-12-10",
                            "needs": "live on the site once pushed"},
    # Follow-up #7 (Alan 2026-12-14): the approved "Stain now. Pay in 4." Klarna brush picture, as Alan
    # sent it. Only the screenshot frame around it was cropped off and it was shrunk for MMS
    # (1347x1348 -> 1000x1001 JPEG); nothing redrawn, no date on the picture.
    "klarna_07_image": {"file": "sterling-klarna-07.jpg", "for": "#7",
                        "path": "/followups/sterling-klarna-07.jpg",
                        "version": "2026-12-14.v1", "bytes": 229_588, "format": "image/jpeg 1000x1001",
                        "sha256": "39fe973e7143bef2bde9e1cb09842fc0421af3ae84badc11ea4675275a1314f7",
                        "owner_approved": "Alan 2026-12-14 (brief: Sequence B follow-up #7 replacement)",
                        "permission": "Sterling's own ad picture: supplied by Alan 2026-12-14",
                        "needs": "live on the site once pushed; Alan checks it on his phone (the small "
                                 "disclosure line at the bottom must be readable)"},
    "project_photos": {"file": "Content Piggy Bank (approved before/after jobs)", "for": "#3",
                       "needs": "approved jobs with age bracket; until then #3 uses its text versions"},
}

# Approved wording that still waits on something outside the words. The
# owner clears a hold (LeadFacts.cleared_holds) once it's set up; until then
# the step shows this reason and never goes out.
LATER_HOLDS: dict[int, str] = {
    18: "gift not set up yet (budget for every yes, how the $5 card is bought and sent, Lilly's gift task)",
    19: "needs a real job in their neighborhood in the next 14 days, that family's OK to use their name and "
        "someone who can stop by (Lilly checks each one)",
    20: "$200 credit terms not set (real cleaning prices, minimum fence job, profit floor, who cleans, "
        "stacking/expiry)",
}

MORNING_ONLY = {18}   # #18 opens "Good morning"
# A morning step that must trail the step before it (owner 2026-12-28): #6 goes
# at 10 AM so its call can be made the same afternoon, but never sooner than
# this after #5 (which follows #4 and can be pushed into Day 3's morning).
AFTER_PREVIOUS = {6: (5, timedelta(hours=2))}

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


# ── #12 One-Month Anniversary Check-In (owner 2026-12-10) ────────────────
# The call is talking points for Lilly, not a script to read straight
# through. [anniversary_*] are filled from the real days since the estimate
# (see anniversary()); [offer_part] only in the offer version.
_S12_CALL = (
    "Hey [first_name]! It's [agent] with Sterling Fence Staining. How have you been?\n\n"
    "(Pause and listen.)\n\n"
    "[anniversary_call]just wanted to thank you for your time and for considering us to take care of your fence.\n\n"
    "I was just curious, did you end up getting your fence taken care of, or is that something you've decided "
    "to hold off on for now?\n\n"
    "(Stop talking and let them explain. Any answer is a good answer. Use only the part below that fits.)\n\n"
    "NOT DONE YET: \"Oh, okay! Is it something you're still considering, or have your plans changed a little?\" "
    "(Listen. Not done doesn't mean they still want it.)\n\n"
    "STILL CONSIDERING: \"Absolutely! Is there anything we could do on our end to make the decision a little "
    "easier for you?\" (Let them say it in their own words. Help only with what they bring up.)\n\n"
    "WAITING / PUTTING IT OFF: \"Totally understandable! Would you prefer that we reconnect sometime down the "
    "road, or would you rather reach out to us whenever you're ready?\" (A date: set the call-back for it. "
    "They'll reach out: write that down, no more sales follow-ups.)\n\n"
    "HIRED SOMEONE ELSE / ALREADY DONE: \"Oh, okay! I hope everything turned out great for you. We really "
    "appreciate you giving us the opportunity in the first place.\" (No offer, nothing about the other company. "
    "Write down what happened; the follow-ups end.)\n\n"
    "NOT INTERESTED / PLANS CHANGED: \"No worries whatsoever! Thank you for letting me know. We really "
    "appreciate your time. Hope you have a wonderful rest of your day!\" (Write it down. Asked us to stop: "
    "stop right away.)\n\n"
    "INTERESTED: answer their question first.[offer_part] If they want to move ahead: \"Would it be helpful if "
    "I went over a few available dates with you?\" Ready to book: help them book. Not ready: that's fine, "
    "don't push."
)
_S12_OFFER_PART = (
    " Then: \"Oh, and before I forget, I did want to make sure you were aware of our current special. "
    "[offer:s12_call] I figured that might be helpful for you to know while you're weighing your options.\" "
    "(Say it once, never again on the call.)"
)
# What the anniversary sentences say, by how sure we are of the date.
_S12_ANNIVERSARY = {
    "exact": {
        "call": "Well, believe it or not, today marks our one-month anniversary since we sent you your estimate, "
                "so happy anniversary to us! Haha.\n\nBut in all seriousness, we ",
        "vm": "Believe it or not, it's already been about a month since we sent you your estimate. Happy one-month "
              "anniversary to us! Haha. ",
        "sms": "Happy one-month estimate anniversary! \U0001F602 ",
    },
    "about": {
        "call": "Well, believe it or not, it's already been about a month since we sent you your estimate.\n\nWe ",
        "vm": "Believe it or not, it's already been about a month since we sent you your estimate. Happy one-month "
              "anniversary to us! Haha. ",
        "sms": "It's been about a month since we sent your estimate! ",
    },
    "unknown": {"call": "We ", "vm": "", "sms": ""},
}


def anniversary(body: str, days_since_estimate: Optional[int]) -> str:
    """#12: 'today marks our one-month anniversary' only on the real 30th
    Houston day after the estimate; a later day says 'about a month'; an
    unknown estimate date makes no month claim at all."""
    if "[anniversary_" not in body:
        return body
    if days_since_estimate == 30:
        k = "exact"
    elif days_since_estimate is not None and days_since_estimate > 30:
        k = "about"
    else:
        k = "unknown"
    words = _S12_ANNIVERSARY[k]
    for part in ("call", "vm", "sms"):
        body = body.replace(f"[anniversary_{part}]", words[part])
    return body


SLOTS: tuple[Slot, ...] = (
    Slot(1, "Day 0 +5 min", "Gratitude", "sms", "approved", offset=5 * M, from_walkthrough=True,
         notes="No offer, no link, no question.",
         variants=(
             Variant("walkthrough", "sms",
                     "Hey [first_name]! It was great speaking with you. Just wanted to thank you for your time "
                     "and for considering Sterling for your fence staining project!",
                     "Full walkthrough"),
             Variant("no_walkthrough", "sms",
                     "Hey [first_name]! Just wanted to thank you for taking the time to reach out to us and for "
                     "considering Sterling for your fence staining project. We really appreciate it!",
                     "Missed, voicemail or busy (no walkthrough)"),
         )),
    Slot(2, "Day 0 +60 min", "Customer assistance", "call_task", "approved", offset=60 * M, from_walkthrough=True,
         reminder=30 * M, grace=120 * M,
         notes="Help, not a close. Owner 2026-12-09: the clock only runs while we are open. 1 hour after the "
               "estimate the call window opens and the caller gets a text (whoever explained the packages, "
               "otherwise Lilly). 30 minutes in with no call, everyone who makes calls gets a text: anyone can "
               "make it. 2 hours in with no call, the backup text goes to the customer. A customer who said "
               "not to call (at work, away, call me later) gets only the text, at the hour mark. "
               "Owner 2026-12-12: no ask for their email (the 2026-12-10 _email wordings are gone).",
         variants=(
             Variant("walkthrough_call", "call_script",
                     "Hey [first_name]! It's [agent] with Sterling Fence Staining. I just wanted to make sure I didn't miss anything "
                     "when we went over your estimate earlier. Was there anything else I could have explained better?",
                     "Full walkthrough: call"),
             Variant("walkthrough_vm", "voicemail",
                     "Hey [first_name], it's [agent] with Sterling Fence Staining. Just wanted to make sure I covered everything for "
                     "you earlier today. If you have any questions, I'm happy to help. Have a great day!",
                     "Full walkthrough: voicemail"),
             Variant("walkthrough_backup", "backup_sms",
                     "Hey [first_name]! Just wanted to make sure we covered everything when we went over your estimate "
                     "earlier. Was there anything we missed or anything I could clarify for you?",
                     "Full walkthrough: backup text"),
             Variant("no_walkthrough_call", "call_script",
                     "Hey [first_name]! It's [agent] with Sterling Fence Staining. I just wanted to make sure you received your "
                     "personalized estimate and see if you had any questions about the three packages we included.",
                     "No walkthrough: call"),
             Variant("no_walkthrough_vm", "voicemail",
                     "Hey [first_name], it's [agent] with Sterling Fence Staining. Just wanted to make sure your estimate came through "
                     "properly. If you have any questions, I'm happy to help. Have a great day!",
                     "No walkthrough: voicemail"),
             Variant("no_walkthrough_backup", "backup_sms",
                     "Hey [first_name]! Just wanted to make sure your personalized estimate came through properly. "
                     "If you have any questions about the three packages, we're happy to help!",
                     "No walkthrough: backup text"),
         )),
    Slot(3, "Day 1 +24h", "Great idea", "sms", "approved", offset=24 * H,
         notes="Owner 2026-12-13 (\"I Have a Great Idea for Your Fence\"): one real finished job, no color "
               "samples line (#9 covers samples). The picture is the after photo of an approved piggy bank job "
               "whose real town and real finish day are known (the photo taken the day the job was marked "
               "finished, Houston time). The words name THAT job's town and the day it was finished, said from "
               "the send moment ('yesterday', 'last Tuesday', 'on November 19'). Fence ages are the AI's sensible "
               "read of each whole conversation (rough ages, the oldest of a range or of the sides, install "
               "years, house age when tied to the fence). Version A (their fence and a finished job about the "
               "same age): says the job's age ('Here's an 8-year-old fence ...'). Version B (age unknown or no "
               "job close to it): no age at all. Their age known: the job closest in age, then newest, then "
               "closest area; unknown: the color they liked, then newest, then closest area. No checked job at "
               "all: a short text-only ask, no picture claimed.",
         variants=(
             Variant("age_match", "mms",
                     "Hey [first_name]! I have a great idea for your fence. Here's [project_age_fence] we finished "
                     "[relative_finish_day] in [verified_project_city]. Thought something like this might look great "
                     "in your backyard!",
                     "A: from the conversations, their fence and a finished job are about the same age",
                     asset="project_photos"),
             Variant("age_match_new", "mms",
                     "Hey [first_name]! I have a great idea for your fence. Here's a fence we finished "
                     "[relative_finish_day] in [verified_project_city], when it was only a few months old. Thought "
                     "something like this might look great in your backyard!",
                     "A, both fences only months old",
                     asset="project_photos"),
             Variant("project", "mms",
                     "Hey [first_name]! I have a great idea for your fence. We finished this one [relative_finish_day] "
                     "in [verified_project_city]. Thought something like this might look great in your backyard!",
                     "B: their age unknown, or no finished job close to it",
                     asset="project_photos"),
             Variant("text_only", "sms",
                     "Hey [first_name]! I have a great idea for your fence. Want me to send you a few pictures of "
                     "fences we've finished recently, so you can see how yours could look?",
                     "No approved job with a checked photo, town and finish day"),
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
                     "\"The quality of the staining is absolutely outstanding, our fence looks flawless and has "
                     "completely transformed the look of our yard.\"",
                     "Graphic unavailable or failed: the exact review as text"),
         )),
    Slot(6, "Day 3, 10 AM", "Process video", "sms", "approved", offset=72 * H, at_local=(10, 0),
         notes="Owner 2026-12-28: a set morning time (10:00 AM Houston on the 3rd calendar day, Sunday "
               "11:00 AM) so the follow-up call can be made that afternoon. If #5 has not gone out at least "
               "2 hours before, #6 moves to the next day's 10 AM, so the two never arrive together or out "
               "of order. "
               "Only with a verified live Sterling video page. No dead link, never claims it was watched. "
               "Owner-approved no-video text does not exist yet: without a link the step waits.",
         variants=(
             Variant("video_link", "sms",
                     "Hey [first_name]! I wanted to give you a behind-the-scenes look at what goes into restoring "
                     "a fence here at Sterling! Here's a quick 30-second video:\n\n[video_url]",
                     "Verified video page live", asset="process_video"),
         )),
    Slot(7, "Day 4 +96h", "Klarna — Pay in 4 + FREE Second Coat", "mms", "approved", offset=96 * H,
         notes="Owner 2026-12-14: replaces the Day 4 video check-in call (no call task, no reminders, no "
               "voicemail, no backup text, no dependency on #6). One automated picture text: Alan's approved "
               "words with the Klarna brush picture, in ONE message. 96 hours after the estimate (the same "
               "spacing as #8), moved into contact hours. The deadline is read at send time, Houston "
               "time, from the same place as the estimate's countdown, and the Promotion Manager must have the "
               "matching approved free second coat promotion live; if not, #7 is skipped and flagged (the "
               "next follow-ups carry on). The link is the customer's own latest interactive estimate, even "
               "when its price has ended (Owner 2026-12-14: that page shows the three packages at regular "
               "price and Klarna checkout still works); a missing or old-style PDF estimate = skipped and "
               "flagged. Anyone "
               "already booked (held day), paid, won, closed or opted out never gets it.",
         variants=(
             Variant("klarna", "mms",
                     "Hey [first_name], it's Alan with Sterling! \U0001F44B\n\n"
                     "Did you know you can get your second coat FREE and pay in 4 interest-free payments with "
                     "Klarna?\n\n"
                     "Just choose your package and select Klarna at checkout.\n\n"
                     "Book by [promotion_deadline] to claim your FREE second coat \U0001F447\n\n"
                     "[estimate_url]",
                     "Free second coat promotion running and the customer's estimate link checked",
                     asset="klarna_07_image"),
         )),
    Slot(8, "Day 5 +120h", "Thinking of you: the four-legged inspector", "mms", "approved", offset=120 * H,
         notes="Owner 2026-12-10 picked option C: Alan's own photo of a dog at a fence, no headline on the "
               "picture, same photo for everyone. No question, no offer, no link, no mention of the estimate. "
               "No text-only version: without the photo #8 is skipped. Days 6-9: no scheduled touches.",
         variants=(
             Variant("inspector", "mms",
                     "Hey [first_name]! Apparently there's a new fence inspector in town. He takes his job pretty "
                     "seriously \U0001F602",
                     "Alan's photo hosted", asset="fence_inspector_photo"),
         )),
    Slot(9, "Day 10, 10 AM", "Saving You Time & Guesswork", "mms", "approved", offset=10 * D, at_local=(10, 0),
         notes="Owner 2026-12-10: replaces the offer heads-up. 10:00 AM Houston on the 10th calendar day "
               "(Sunday: 11:00 AM). Goes out year-round, whatever offer is or isn't running: no offer, no "
               "discount, no countdown, no ask to book. Value only: why phone colors look different, and the "
               "samples come to the cleaning appointment they book (never a separate trip). Picture text "
               "with Alan's stain-samples photo; if the photo isn't on the site, the same words go as a plain "
               "text. Replies go to Amy / Lilly.",
         variants=(
             Variant("samples", "mms",
                     "Hey [first_name]! Choosing a stain color from a small phone screen can be tricky, especially since lighting and screen settings can change how colors appear. To save you some time and guesswork, we can bring complimentary wood stain samples to your fence cleaning appointment, so you can compare colors in your own backyard before making your final selection!",
                     "Alan's stain-samples photo hosted", asset="stain_samples_photo"),
             Variant("text_only", "sms",
                     "Hey [first_name]! Choosing a stain color from a small phone screen can be tricky, especially since lighting and screen settings can change how colors appear. To save you some time and guesswork, we can bring complimentary wood stain samples to your fence cleaning appointment, so you can compare colors in your own backyard before making your final selection!",
                     "Photo not on the site: the same words, no picture"),
         )),
    Slot(10, "Day 14, 10 AM", "Informational link: protect your investment", "sms", "approved",
         offset=14 * D, at_local=(10, 0),
         notes="Owner decision 2026-12-05 (with the sales mentor): an independent article, This Old House, "
               "not a Sterling page. Same article for everyone. No text-only version: if the link is "
               "confirmed broken the step waits and is flagged; an uncertain check is reviewed first. Never "
               "claim This Old House recommends Sterling. Wording A (Alan, 2026-12-10): pure value, no pitch, "
               "no ask, no offer, no fear, no estimate; the Houston line is Sterling's own remark.",
         variants=(
             Variant("article", "sms",
                     "Hey [first_name]! Here's a good article from This Old House about protecting outdoor wood "
                     "from the elements. Especially useful with the weather we get here in Houston!"
                     "\n\n[verified_article_url]",
                     "Approved article link checked", asset="article_protect_investment"),
         )),
    Slot(11, "Day 21, 10 AM", "Owner thank-you email (video version waits on Alan)", "email", "approved",
         offset=21 * D, at_local=(10, 0),
         notes="Owner 2026-12-05 + brief 2026-12-08, wording Option B (gratitude) 2026-12-10: one email from "
               "Alan that thanks them for their time, nothing else. No ask to book, reply or decide, no offer, "
               "no estimate or booking link, no urgency, no 'holding you back', no SMS backup (no usable email "
               "= skipped and recorded). The text-only thank-you is the default. The video version (V3, "
               "/owner-message: clickable thumbnail of Alan + 'Watch my quick video message.' link) is used "
               "only when the video is marked ready, the switch is on and this send's link is verified; "
               "otherwise the text-only thank-you goes, never a mention of a missing video. HELD 2026-12-10: "
               "the V3 video asks 'What's holding you back?' and 'Just reply to this email', which this "
               "email must not do. One #11 per enrollment.",
         variants=(
             Variant("personal_email", "email",
                     "Hey [first_name],\n\n"
                     "I just wanted to personally thank you for taking the time to consider Sterling. I know your "
                     "time is valuable, and I genuinely appreciate the opportunity to connect with you.\n\n"
                     "Hope you and your family are doing well!\n\n"
                     "Alan\nOwner | Sterling Fence Staining",
                     "Text-only thank-you (no video, or the video isn't ready)",
                     subject="Just wanted to say thank you"),
             Variant("video_email", "email",
                     "Hey [first_name],\n\n"
                     "I just wanted to personally thank you for taking the time to consider Sterling. I know your "
                     "time is valuable, and I genuinely appreciate the opportunity to connect with you.\n\n"
                     "I put together a quick video message for you below.\n\n"
                     "[owner_video_url]\n\n"
                     "Hope you and your family are doing well!\n\n"
                     "Alan\nOwner | Sterling Fence Staining",
                     "Video version: clickable picture of Alan + 'Watch my quick video message.' link "
                     "(wording approved 2026-12-10; the video itself waits on Alan)",
                     subject="Just wanted to say thank you", asset="owner_video"),
         )),
    Slot(12, "Day 30, whole day", "One-Month Anniversary Check-In", "call_task", "approved", offset=30 * D,
         call_day=True,
         notes="Owner 2026-12-10: a friendly, thank-you-first check-in (was 'Promotional closing call'). As easy "
               "to say no, not now or 'we hired someone' as yes. No closing question, no 'what's holding you "
               "back?'. Lilly reads the opening, then listens and uses only the talking point that fits. The "
               "offer is a talking point in the call only, and only when an approved offer with #12 wording "
               "(s12_call) is running; never in the voicemail or the text. 'Today marks our one-month "
               "anniversary' only on the real 30th day (Houston); otherwise 'about a month'; estimate date "
               "unknown = no month claim. Same whole-day rules as #7: task at the day's opening, one afternoon "
               "reminder, answered or voicemail = no text, no answer + no voicemail = text right away, never "
               "called = text 15 min before closing, once.",
         variants=(
             Variant("call_offer", "call_script", _S12_CALL.replace("[offer_part]", _S12_OFFER_PART),
                     "Call, an approved offer with #12 wording is running", uses_offer=True),
             Variant("call", "call_script", _S12_CALL.replace("[offer_part]", ""),
                     "Call, no offer running"),
             Variant("voicemail", "voicemail",
                     "Hey [first_name]! It's [agent] with Sterling Fence Staining. [anniversary_vm]Just wanted to "
                     "check in and see how things were going on your end. Either way, we really appreciate your time "
                     "and hope you're doing well!",
                     "Voicemail, offer or not (approved by Alan 2026-12-10)"),
             Variant("backup", "backup_sms",
                     "Hey [first_name]! [anniversary_sms]It's [agent] with Sterling Fence Staining. Just curious where things ended "
                     "up with your fence project. Whether you've gotten it done, put it on hold, or are still "
                     "considering it, it's totally fine either way!",
                     "Backup text, offer or not (approved by Alan 2026-12-10)"),
         )),
    Slot(13, "Day 40, 10 AM", "Thinking about you (funny + real transformation)", "mms", "approved",
         offset=40 * D, at_local=(10, 0),
         notes="Owner 2026-12-05: light and a little funny, then a real Sterling before/after of ONE job. "
               "Exact words, no question, no offer, no link. Picture missing = the step waits and is flagged "
               "(the text-only version is not approved). Same picture for everyone for now.",
         variants=(
             Variant("transformation", "mms",
                     "Hey [first_name]! Your fence called and asked when it's getting its makeover. \U0001F602 "
                     "Thought you'd get a kick out of this transformation.",
                     "Approved same-job before/after picture ready", asset="transformation_day40"),
             Variant("text_only", "sms",
                     "Hey [first_name]! Your fence called and asked when it's getting its makeover. \U0001F602 "
                     "Just thought of you and hope you're doing well!",
                     "No picture (proposed only, off)", approved=False),
         )),
    Slot(14, "Day 50, 10 AM", "Exclusive three-color inventory upgrade", "mms", "approved",
         offset=50 * D, at_local=(10, 0),
         notes="Owner 2026-12-05 (replaces the SMS-only #14): Legacy at the Signature price because of extra "
               "solid stain. Savings = this estimate's Legacy minus Signature. One text with three real photos "
               "in order: Pine Bark, Chocolate Chip, October Brown. Any photo missing or not approved, or "
               "prices not right = the step waits and is flagged (no shelf check: owner). No two-color version, no text "
               "without photos, no reminder if they don't answer.",
         variants=(
             Variant("three_colors", "mms",
                     "Hey [first_name]! We currently have some extra solid stain in our inventory, so we're "
                     "offering a complimentary upgrade from our Signature package to our longer-lasting Legacy "
                     "package. For your fence, that would be a $[upgrade_savings] savings!\n\n"
                     "The three colors we have available are Pine Bark, Chocolate Chip and October Brown. "
                     "Do any of these colors catch your eye?",
                     "Prices and all three photos check out", asset="inventory_colors"),
         )),
    Slot(15, "Day 60, 10 AM", "Personal video consultation offer", "sms", "approved",
         offset=60 * D, at_local=(10, 0),
         notes="Owner 2026-12-05: Grant Cardone's Day 60 personal visit, done as a free 5-10 minute live video "
               "call (FaceTime, Google Meet or WhatsApp, whatever the customer has). No offer, link or "
               "attachment. Waits until someone is set to take the calls (who, hours, how they're booked). "
               "Amy/Lilly book it from the reply. No reminder if they don't answer.",
         variants=(
             Variant("video_consult", "sms",
                     "Hey [first_name]! We'd still love the opportunity to earn your business. If it would be "
                     "helpful, we'd be happy to jump on a quick video call with you, take a closer look at your "
                     "fence and answer any questions you might have. Would you be interested?",
                     "Someone is set up to take video calls"),
         )),
    Slot(16, "Day 75, 10 AM", "Personalized photo mockup", "mms", "pending",
         offset=75 * D, at_local=(10, 0),
         notes="Owner 2026-12-05: strategy approved, feasibility pending. Only ~2% of unsold leads have a "
               "photo of their own fence (checked 2026-12-05), so most would get the 'send us a picture' text. "
               "Off until the scripts, the AI-preview process, its label and a human check are approved.",
         variants=(
             Variant("mockup", "mms",
                     "Hey [first_name]! We put together a little preview of what your fence could look like with "
                     "a fresh coat of stain. Thought you'd enjoy seeing the possibilities for your own backyard!",
                     "We have their fence photo + an approved AI preview (proposed)", approved=False),
             Variant("ask_for_photo", "sms",
                     "Hey [first_name]! We'd love to show you what your fence could look like after it's restored. "
                     "If you send us a quick picture of your fence, we can put together a complimentary visual "
                     "preview for you. Interested?",
                     "No fence photo on file (proposed)", approved=False),
         )),
    Slot(17, "Day 90, whole day", "Management call (Alan)", "call_task", "approved", offset=90 * D,
         call_day=True, assignee="alan",
         notes="Owner 2026-12-05: Alan himself, never Lilly by default. Same whole-day rules as #7/#12 (no "
               "2-hour timer): answered or voicemail left = no text; no answer and no voicemail = text right "
               "away; never called by closing = text at the cutoff. No offer; any incentive is Alan's own call. "
               "Delegating later needs that manager's real name/role and new approved wording.",
         variants=(
             Variant("call", "call_script",
                     "Hey [first_name]! This is Alan, the owner of Sterling Fence Staining. How are you doing?\n\n"
                     "I was going through some of our previous estimates and noticed we never had the opportunity "
                     "to take care of your fence.\n\n"
                     "I wanted to personally reach out and see if there was anything we could have done differently "
                     "to earn your business.\n\n"
                     "Is there anything I could personally help you with to get this project moving forward?",
                     "Alan's live call (a guide: read the estimate and history first)"),
             Variant("vm", "voicemail",
                     "Hey [first_name]! Alan here, the owner of Sterling Fence Staining. I wanted to personally reach "
                     "out and see if there's anything we could have done differently to earn your business. Feel "
                     "free to give me a call back. Hope you're doing great!",
                     "No answer, voicemail left (then no text)"),
             Variant("backup", "backup_sms",
                     "Hey [first_name]! Alan here, the owner of Sterling Fence Staining. I wanted to personally reach "
                     "out and see if there's anything we could have done differently to earn your business. I'd "
                     "love to hear your thoughts!",
                     "Never called by the cutoff, or no voicemail possible, or text-only customer"),
         )),
    # ── Days 100-365 (owner handoff 2026-12-05). Written word for word, all
    # switched off. Approved = the wording is approved; each still waits on
    # the hold or picture named in LATER_HOLDS / ASSETS before it can go out.
    Slot(18, "Day 100, 10 AM", "Coffee on us ($5 Starbucks gift)", "sms", "approved",
         offset=100 * D, at_local=(10, 0),
         notes="Owner 2026-12-05: goodwill, nothing to buy. Morning only ('Good morning'): if 10 AM falls on "
               "a Sunday it goes at the 11 AM opening, never a 'Good morning' after noon. On yes: "
               "one gift task to Lilly, bought by hand only after they accept, one gift per customer ever, "
               "cost recorded, never the gift code in reports. A yes is not buying interest.",
         variants=(
             Variant("coffee", "sms",
                     "Good morning, [first_name]! We thought we'd do something a little different and brighten "
                     "your morning. We'd love to send you a $5 Starbucks gift card so you can enjoy a coffee on us "
                     "today! ☕ Would you like us to send it over?",
                     "Gift budget, buying method and Lilly's gift task are set"),
         )),
    Slot(19, "Day 120, 10 AM", "In your neighborhood (named nearby job)", "sms", "approved",
         offset=120 * D, at_local=(10, 0),
         notes="Owner 2026-12-05, option A: a REAL job booked in the next 14 days in their subdivision (or a "
               "nearby community the owner's rule allows), that family's OK to use their last name, and someone "
               "who can actually stop by. Lilly checks and approves each one by hand. Never a made-up name, never "
               "an address. Nothing qualifies = the step waits (no unnamed version approved).",
         variants=(
             Variant("neighbor_job", "sms",
                     "Hey [first_name]! Guess what? We're going to be staining the [verified_family_name] family's "
                     "fence in your neighborhood within the next couple of weeks! Since we'll already be nearby, "
                     "would you like us to stop by and take a look at yours?",
                     "Real nearby job, the family's OK, someone free to stop by"),
         )),
    Slot(20, "Day 150, 10 AM", "$200 exterior cleaning credit", "sms", "approved",
         offset=150 * D, at_local=(10, 0),
         notes="Owner 2026-12-05: $200 toward ONE of driveway, window or gutter cleaning when they book the "
               "fence. A credit, not cash; above $200 they pay the difference only after being told and "
               "agreeing. Waits on real cleaning prices, the minimum fence job, profit floor, who does the "
               "cleaning and the credit rules (stacking, expiry). No deadline.",
         variants=(
             Variant("cleaning_credit", "sms",
                     "Hey [first_name]! We've got something special for you! We'd love to give you $200 toward "
                     "complimentary driveway, window or gutter cleaning when you book your fence staining "
                     "project.\n\nYou get to choose which service you'd like. Which one would be most helpful "
                     "for your home?",
                     "Credit terms, prices and who does the cleaning are set"),
         )),
    Slot(21, "Day 180, 10 AM", "Restore vs replace (picture)", "mms", "approved",
         offset=180 * D, at_local=(10, 0),
         notes="Owner 2026-12-05: bold black/cream/gold picture, 'WHY REPLACE IT IF YOU CAN RESTORE IT?'. The "
               "$2,400 / $7,500 / $5,100 numbers were only an example: real numbers need a documented local job "
               "of the same size and scope. No picture = the step waits (no text-only version).",
         variants=(
             Variant("restore_vs_replace", "mms",
                     "Hey [first_name]! Before spending thousands replacing your fence, it might be worth seeing "
                     "if we can still save it. Take a look at this!",
                     "Approved picture with checked numbers", asset="restore_vs_replace"),
         )),
    Slot(22, "Day 210, 10 AM", "Still here when you're ready (picture)", "mms", "approved",
         offset=210 * D, at_local=(10, 0),
         notes="Owner 2026-12-05: one real finished Sterling backyard photo, 'STILL HERE WHEN YOU'RE READY.' / "
               "'Beautiful fences. Beautiful backyards.' No offer, no link. No picture = the step waits.",
         variants=(
             Variant("still_here", "mms",
                     "Hey [first_name]! Just wanted to pop back up and let you know we're still here whenever "
                     "you're ready to get your fence taken care of.",
                     "Approved picture", asset="still_here_photo"),
         )),
    Slot(23, "Day 240, whole day", "Owner apology / feedback call (Alan)", "call_task", "pending",
         offset=240 * D, call_day=True, assignee="alan",
         notes="Owner 2026-12-05 chose a call (not a text). Last-shown words kept; final OK needed. Same "
               "whole-day rules as #17. No discount, no blame, no admitting a problem nobody confirmed.",
         variants=(
             Variant("call", "call_script",
                     "Hey [first_name]! Alan here, the owner of Sterling Fence Staining. How have you been?\n\n"
                     "I know it's been quite a while since we put together your fence estimate, but I wanted to "
                     "personally reach out.\n\n"
                     "If there's anything we could've done better to earn your business, I sincerely apologize.\n\n"
                     "I'd really love to know if there's anything we could have done differently.",
                     "Alan's live call (last shown, final OK needed)", approved=False),
             Variant("vm", "voicemail",
                     "Hey [first_name]! Alan here, the owner of Sterling. I know it's been a while, but I wanted to "
                     "personally reach out and see if there's anything we could've done better to earn your "
                     "business. I'd love to hear your feedback. Hope you're doing well!",
                     "No answer, voicemail left (then no text)", approved=False),
             Variant("backup", "backup_sms",
                     "Hey [first_name]! Alan here, the owner of Sterling. If there's anything we could've done "
                     "better when helping you with your fence project, I sincerely apologize. I'd genuinely love "
                     "to hear your feedback. We're always looking to improve!",
                     "Never called by the cutoff, or no voicemail possible", approved=False),
         )),
    Slot(24, "Day 270, 10 AM", "Foot in the door (chocolate boot joke)", "mms", "approved",
         offset=270 * D, at_local=(10, 0),
         notes="Owner 2026-12-05, option 1: a clearly-a-joke chocolate cowboy boot picture, 'WE'D STILL LOVE TO "
               "EARN YOUR BUSINESS!'. No real gift promised, no discount, no link. No picture = the step waits.",
         variants=(
             Variant("chocolate_boot", "mms",
                     "Hey [first_name]! After nine months of trying to get our foot in the door, we figured we'd "
                     "try a different approach. \U0001F602",
                     "Approved picture", asset="chocolate_boot"),
         )),
    Slot(25, "Day 300, 10 AM", "Trusted by Houston homeowners (real reviews)", "mms", "approved",
         offset=300 * D, at_local=(10, 0),
         notes="Owner 2026-12-05: real customer photos (two) and real reviews with their OK; five stars only "
               "where those reviews are five stars, no made-up overall rating. Different proof from #5 if "
               "possible. No picture = the step waits.",
         variants=(
             Variant("social_proof", "mms",
                     "Hey [first_name]! Don't just take our word for it. See why homeowners around Houston "
                     "continue to trust Sterling with their fences!",
                     "Approved picture with checked reviews", asset="social_proof"),
         )),
    Slot(26, "Day 330, whole day", "Referral call (Lilly)", "call_task", "pending",
         offset=330 * D, call_day=True, assignee="lilly",
         notes="Owner 2026-12-05 chose a call. Last-shown words kept; the voicemail is new (proposed only). If "
               "they still need it, close on the current estimate; if someone else did it, record that and stop "
               "selling that project. Never contact a referred person without their OK. No referral reward.",
         variants=(
             Variant("call", "call_script",
                     "Hey [first_name]! It's Lilly with Sterling Fence Staining. How have you been?\n\n"
                     "I know it's been quite a while since we put together your fence staining estimate. Did you "
                     "ever end up getting your fence taken care of?\n\n"
                     "If now isn't the right time, no worries at all! By any chance, do you know any friends, "
                     "family or neighbors who might need their fence stained? We'd love to help them out!",
                     "Lilly's live call (last shown, final OK needed)", approved=False),
             Variant("vm", "voicemail",
                     "Hey [first_name]! It's Lilly with Sterling Fence Staining. I wanted to see if you ever got "
                     "your fence taken care of, and if you know anyone who could use our help, we'd love an "
                     "introduction. Hope you're doing well!",
                     "No answer, voicemail left (proposed, never approved)", approved=False),
             Variant("backup", "backup_sms",
                     "Hey [first_name]! It's been a while since we put together your fence estimate. If now isn't "
                     "the right time, no worries! Do you know any friends, family or neighbors who could use our "
                     "help with their fence?",
                     "Never called by the cutoff, or no voicemail possible", approved=False),
         )),
    Slot(27, "Day 365, whole day", "Anniversary closing call (Lilly), PROPOSED", "call_task", "pending",
         offset=365 * D, call_day=True, assignee="lilly",
         notes="Proposed 2026-12-05, not approved. One calendar year after the estimate day is the open "
               "question (Day 365 vs the same date next year in a leap year). No voicemail written yet. "
               "Anniversary words only on the right day; never a catch-up. Campaign Completed only by the "
               "approved rule, never because later steps were off.",
         variants=(
             Variant("call", "call_script",
                     "Hey [first_name]! It's Lilly with Sterling Fence Staining. Happy anniversary!\n\n"
                     "Believe it or not, it's officially been a year since we put together your fence staining "
                     "estimate! \U0001F602\n\n"
                     "I wanted to see if you ever ended up getting your fence taken care of.\n\n"
                     "If not, we'd still love the opportunity to earn your business. What would it take for us "
                     "to get your fence on our schedule?",
                     "Lilly's live call (proposed)", approved=False),
             Variant("backup", "backup_sms",
                     "Hey [first_name]! Happy anniversary! It's officially been a year since we put together your "
                     "fence estimate. \U0001F602 Did you ever end up getting it taken care of?",
                     "Picture text if never called (proposed)", asset="anniversary_graphic", approved=False),
         )),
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
    # "Mr. Cullen" / "Mrs. Arnold" when the call listener (or staff) saved how
    # they sound; "" = no label on file, the first name is used (Alan 2026-12-10).
    greeting_name: str = ""
    city: str = ""
    agent: str = ""
    walkthrough: bool = False
    color_explained: str = "unknown"        # yes | no | unknown
    project_match: Optional[dict] = None    # #3 great_idea_pick(): {"version", "city", "relative_day", "photos", "job_age", "job_age_rough", ...}
    color_liked: str = ""                   # #3: the stain color the customer said they liked (booking or call)
    email_usable: bool = True               # valid, permitted, not restricted
    email_failed: bool = False              # CONFIRMED terminal failure only
    assets_ready: dict = field(default_factory=dict)   # asset key -> bool
    video_url: str = ""
    owner_video_url: str = ""               # #11: this send's tracked /owner-message link (verified)
    owner_video_on: bool = False            # #11: Alan switched the video email on
    article_url: str = ""
    upgrade_savings: str = ""               # #14: "600" from the estimate, "" = not priced
    upgrade_blocked: str = ""               # #14: first reason inventory_upgrade.check failed
    video_consult_ready: bool = False       # #15: someone is set to take video calls (owner sets it)
    verified_family_name: str = ""          # #19: the nearby family's last name, with their OK (Lilly)
    cleared_holds: frozenset = frozenset()  # slot numbers whose LATER_HOLDS reason the owner cleared
    days_since_estimate: Optional[int] = None  # #12: Houston calendar days from the estimate to today
    promotion_deadline: str = ""            # #7: "December 25", read at send time (Houston)
    promotion_blocked: str = ""             # #7: why no free second coat deadline can be quoted
    estimate_url: str = ""                  # #7: the customer's own latest estimate link (https)
    estimate_blocked: str = ""              # #7: why that link can't be sent (none, old PDF, booked...)


GREAT_IDEA_KEYS = ("age_match", "age_match_new", "project")


def fence_age_words(years, rough: bool = False) -> str:
    """The pictured fence for version A: 8 -> "an 8-year-old fence", 5 -> "a 5-year-old fence",
    a rough estimate -> "a roughly 8-year-old fence". "" when unknown or under a year (that
    case has its own wording)."""
    if years is None or years == "":
        return ""
    y = int(years)
    if y < 1:
        return ""
    if rough:
        return f"a roughly {y}-year-old fence"
    article = "an" if (y in (8, 11, 18) or 80 <= y < 90) else "a"
    return f"{article} {y}-year-old fence"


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
        # Alan 2026-12-12: never asks for their email, whether or not we have one.
        return [variant(2, f"{p}_call"), variant(2, f"{p}_vm"), variant(2, f"{p}_backup")]
    if n == 3:
        m = facts.project_match
        if m and m.get("photos") and m.get("city") and m.get("relative_day"):
            if m.get("version") == "A" and m.get("job_age") is not None:
                return [variant(3, "age_match_new" if m["job_age"] < 1 else "age_match")]
            return [variant(3, "project")]
        return [variant(3, "text_only")]
    if n == 4:
        if facts.email_usable and not facts.email_failed:
            return [variant(4, "email")]
        return [variant(4, "text_backup")]
    if n == 5:
        return [variant(5, "testimonial" if facts.assets_ready.get("testimonial_graphic") else "review_text")]
    if n == 6:
        return [variant(6, "video_link")]
    if n == 7:
        return [variant(7, "klarna")]
    if n == 11:
        v = variant(11, "video_email")
        use_video = (v.approved and facts.owner_video_on and facts.assets_ready.get("owner_video")
                     and (facts.owner_video_url or "").startswith("https://"))
        return [v if use_video else variant(11, "personal_email")]
    if n == 13:
        return [variant(13, "transformation" if facts.assets_ready.get("transformation_day40") else "text_only")]
    if n == 17:
        return [variant(17, "call"), variant(17, "vm"), variant(17, "backup")]
    if n == 14:
        return [variant(14, "three_colors")]
    if n == 15:
        return [variant(15, "video_consult")]
    if n == 12:
        # The offer is only ever a talking point in the call; voicemail and text are the same for everyone.
        call = variant(12, "call_offer") if has("s12_call") else variant(12, "call")
        return [call, variant(12, "voicemail"), variant(12, "backup")]
    if n == 8:
        return [variant(8, "inspector")]
    if n == 9:
        return [variant(9, "samples" if facts.assets_ready.get("stain_samples_photo") else "text_only")]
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
        values = {"first_name": facts.name, "greeting_name": facts.greeting_name,
                  "city": facts.city, "agent": facts.agent,
                  # #3 names the featured job's real town and finish day (Alan 2026-12-13).
                  "verified_project_city": (facts.project_match or {}).get("city", ""),
                  "relative_finish_day": (facts.project_match or {}).get("relative_day", ""),
                  "project_age_fence": fence_age_words((facts.project_match or {}).get("job_age"),
                                                       (facts.project_match or {}).get("job_age_rough", False)),
                  "video_url": facts.video_url, "owner_video_url": facts.owner_video_url,
                  "verified_article_url": facts.article_url,
                  "upgrade_savings": facts.upgrade_savings,
                  "verified_family_name": facts.verified_family_name,
                  "promotion_deadline": facts.promotion_deadline, "estimate_url": facts.estimate_url}
        body = anniversary(v.body, facts.days_since_estimate)
        send_kind = v.channel
        blocked = ""
        if v.key == "email":
            body = body.replace("[owner_portrait]\n\n", "").replace("[owner_portrait]", "")
        if v.key in ("personal_email", "video_email") and not facts.email_usable:
            blocked = "no usable email (no text version approved): skipped"
        if v.key == "text_backup" and not facts.assets_ready.get("owner_portrait"):
            send_kind = "sms"
        rendered = render(body, values, clauses, channel=send_kind)
        if blocked:
            pass
        elif n == 7 and facts.promotion_blocked:
            blocked = f"no free second coat promotion to quote: {facts.promotion_blocked}"
        elif n == 7 and facts.estimate_blocked:
            blocked = f"estimate link not sendable: {facts.estimate_blocked}"
        elif rendered.blocked:
            blocked = rendered.blocked
        elif not v.approved:
            blocked = "wording not approved yet"
        elif n == 14 and facts.upgrade_blocked:
            blocked = facts.upgrade_blocked
        elif n == 15 and not facts.video_consult_ready:
            blocked = "video calls not set up yet (who takes them, hours, how they're booked)"
        elif n in LATER_HOLDS and n not in facts.cleared_holds:
            blocked = LATER_HOLDS[n]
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
    if s.call_day:
        day = anchor.astimezone(hours.CENTRAL).date() + timedelta(days=(s.offset or timedelta(0)).days)
        return hours.day_call_times(day)["open"]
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
        if s.at_local is not None:
            # A calendar day, not a clock offset: Day N at the set Houston
            # time (DST-safe), whatever time of day the estimate went out.
            day = (base.astimezone(hours.CENTRAL).date() + timedelta(days=(s.offset or timedelta(0)).days))
            raw = datetime(day.year, day.month, day.day, s.at_local[0], s.at_local[1],
                           tzinfo=hours.CENTRAL).astimezone(timezone.utc)
    if s.kind == "call_task":
        # Timed call (#2): the wait runs on the paused clock (open hours only).
        return hours.add_open(base, s.offset or timedelta(0))
    out = hours.next_open(raw)
    if n in AFTER_PREVIOUS and s.at_local is not None:
        prev_n, gap = AFTER_PREVIOUS[n]
        prev = (actual or {}).get(prev_n) or due_at(prev_n, anchor, walkthrough_end=walkthrough_end, actual=actual)
        while prev is not None and out < prev + gap:
            nd = out.astimezone(hours.CENTRAL).date() + timedelta(days=1)
            out = hours.next_open(datetime(nd.year, nd.month, nd.day, s.at_local[0], s.at_local[1],
                                           tzinfo=hours.CENTRAL).astimezone(timezone.utc))
    if n in MORNING_ONLY:
        # "Good morning" never goes out after noon (Sunday opens 11:00, still morning)
        # moves to the next day's 10 AM.
        while out.astimezone(hours.CENTRAL).hour >= 12:
            nd = out.astimezone(hours.CENTRAL).date() + timedelta(days=1)
            out = hours.next_open(datetime(nd.year, nd.month, nd.day, 10, 0,
                                           tzinfo=hours.CENTRAL).astimezone(timezone.utc))
    return out


def backup_text_at(n: int, opens: datetime) -> Optional[datetime]:
    """When the timed call's backup text is due: the call window's opening
    plus the grace, on the paused clock. None for anything but a timed call."""
    s = slot(n)
    if s.kind != "call_task" or s.call_day or s.grace is None:
        return None
    return hours.add_open(opens, s.grace, end_ok=True)


def call_reminder_at(n: int, opens: datetime) -> Optional[datetime]:
    """When everyone gets the "still not called" text for the timed call."""
    s = slot(n)
    if s.kind != "call_task" or s.call_day or s.reminder is None:
        return None
    return hours.add_open(opens, s.reminder, end_ok=True)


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
        if s.call_day and (s.reminder or s.grace):
            errs.append(f"#{s.number} full-day call must not carry a timed reminder/grace")
        if s.kind == "call_task" and not s.call_day and (s.reminder is None or s.grace is None):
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


# ── One source for the screen and the engine ─────────────────────────────

def _slot_signature(s: Slot) -> dict:
    sec = lambda td: int(td.total_seconds()) if td is not None else None  # noqa: E731
    return {"n": s.number, "day": s.day, "purpose": s.purpose, "kind": s.kind, "status": s.status,
            "offset": sec(s.offset), "after_slot": s.after_slot, "after": sec(s.after),
            "walk": s.from_walkthrough, "reminder": sec(s.reminder), "grace": sec(s.grace),
            "at": list(s.at_local) if s.at_local else None, "call_day": s.call_day, "who": s.assignee,
            "v": [[v.key, v.channel, v.body, v.subject, v.asset, v.approved, v.uses_offer] for v in s.variants]}


def fingerprint() -> str:
    """Short hash of every slot's wording, timing and status. The engine's
    saved steps carry it; a mismatch means the saved steps are stale."""
    import hashlib
    import json as _json
    blob = _json.dumps([_slot_signature(s) for s in SLOTS], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def day_offset_days(n: int) -> float:
    """Planned offset of slot n from the anchor, in days (for sorting and the
    engine's saved row; the exact due time always comes from due_at)."""
    s = slot(n)
    if s.after_slot is not None:
        return day_offset_days(s.after_slot) + (s.after or timedelta(0)).total_seconds() / 86400
    return round((s.offset or timedelta(0)).total_seconds() / 86400, 4)


CHANNEL_LABEL = {"sms": "Text", "mms": "Picture text", "email": "Email", "call_task": "Call"}


def channel_label(s: Slot) -> str:
    if s.kind == "call_task":
        who = {"lilly": "Lilly", "alan": "Alan"}.get(s.assignee, "Lilly")   # "" = the follow-up caller (Lilly)
        return f"Call ({who})"
    return CHANNEL_LABEL.get(s.kind, s.kind)


# ── The screen's "every version" view (Alan 2026-12-09) ──────────────────
# Each slot shows every version of its words side by side, labelled with the
# kind of customer who gets it, filled in for one example customer, with the
# real picture / video / link that goes with it. Reads nothing, sends nothing.

SITE = "https://estimate.sterlingfencetx.com"
EXAMPLE_VALUES = {"first_name": "Michael", "city": "Cypress", "verified_project_city": "League City",
                  "relative_finish_day": "last Tuesday", "project_age_fence": "an 8-year-old fence",
                  "video_url": f"{SITE}/difference", "owner_video_url": f"{SITE}/owner-message",
                  "upgrade_savings": "600", "verified_family_name": "Johnson",
                  "promotion_deadline": "December 25", "estimate_url": f"{SITE}/p/Ab12Cd34Ef56Gh78"}


def _media(asset: str) -> list[dict]:
    """What the customer sees besides the words: a picture, a video or a
    link card; 'missing' (with what it still needs) when it isn't made."""
    a = ASSETS.get(asset) or {}
    if not asset:
        return []
    if asset == "owner_portrait":
        return [{"type": "image", "url": "/team/sterling_owner_email_portrait.jpg", "label": "Alan's photo"}]
    if asset == "testimonial_graphic":
        return [{"type": "image", "url": a.get("path", ""), "label": "Majdi Radaideh's review"}]
    if asset == "fence_inspector_photo" and a.get("path"):
        return [{"type": "image", "url": a["path"], "label": "The fence inspector"}]
    if asset == "klarna_07_image" and a.get("path"):
        return [{"type": "image", "url": a["path"], "label": "Stain now. Pay in 4. (Klarna)"}]
    if asset == "stain_samples_photo" and a.get("path"):
        return [{"type": "image", "url": a["path"], "label": "Alan with the stain samples"}]
    if asset in ("process_video", "owner_video"):
        return [{"type": "video", "url": a.get("path", ""), "poster": a.get("thumbnail", ""),
                 "page": a.get("page", ""), "label": a.get("file", "")}]
    if asset == "article_protect_investment":
        return [{"type": "link", "url": a.get("url", ""), "label": a.get("title", ""),
                 "source": a.get("publication", "")}]
    if asset == "inventory_colors":
        return [{"type": "image", "url": f"/followups/sterling_color_{c}_2026-12-05.jpg",
                 "label": c.replace("_", " ").title()} for c in ("pine_bark", "chocolate_chip", "october_brown")]
    return [{"type": "missing", "label": a.get("file", asset), "note": a.get("needs", "")}]


def example_versions(n: int, offer_clauses: Optional[dict] = None) -> list[dict]:
    """Every version of slot n, filled in for the example customer (Michael
    in Cypress), offer versions with the preview offer's sentences."""
    s = slot(n)
    agent = {"alan": "Alan"}.get(s.assignee, "Lilly")
    values = dict(EXAMPLE_VALUES, agent=agent,
                  verified_article_url=(ASSETS.get("article_protect_investment") or {}).get("url", ""))
    if n == 7:
        # #7 shows today's real deadline (the same one the estimate countdown shows).
        from services import second_coat
        values["promotion_deadline"] = second_coat.deadline_words() or "(no free second coat running today)"
    clauses = offer_clauses or {}
    out = []
    offer_split = s.kind == "call_task" and any("[offer:" in x.body for x in s.variants)

    def group(v: Variant) -> str:
        """Call steps: which kind of customer this call / voicemail / text set is for."""
        if v.key.startswith("no_walkthrough"):
            return "No walkthrough (missed the call, voicemail or busy)"
        if v.key.startswith("walkthrough"):
            return "Had the full walkthrough"
        if offer_split:
            return "An offer is running" if "[offer:" in v.body else "No offer running"
        return ""

    shown = [(v, group(v) if s.kind == "call_task" else "") for v in s.variants]
    if n == 12:
        # One voicemail and one text for everyone: shown under both kinds of customer.
        calls = [v for v in s.variants if v.channel == "call_script"]
        shared = [v for v in s.variants if v.channel != "call_script"]
        shown = [(x, group(c)) for c in calls for x in (c, *shared)]
    for v, grp in shown:
        body = anniversary(v.body, 30)            # the example customer is on the real 30th day
        body = body.replace("[owner_portrait]\n\n", "").replace("[owner_portrait]", "")
        r = render(body, values, clauses, channel=v.channel)
        text = r.text or body                     # unrenderable = show the raw words, never hide them
        filled = [x for x in {first_name(values["first_name"]), values["city"], agent,
                              values["upgrade_savings"], values["verified_family_name"]}
                  if x and x in text and f"[{x}]" not in body]
        offer_bits = [c for c in clauses.values() if c and c in text]
        out.append({"key": v.key, "channel": v.channel, "when": v.when, "subject": v.subject,
                    "text": text, "approved": v.approved, "uses_offer": "[offer:" in v.body,
                    "group": grp,
                    "filled": filled, "offer_bits": offer_bits, "media": _media(v.asset),
                    "segments": r.segments, "unrendered": r.blocked})
    return out


def engine_steps() -> list[dict]:
    """The rows the engine saves for Sequence B: one per slot, pointing back
    here by version + fingerprint. No words are copied into the engine."""
    fp = fingerprint()
    return [{"slot": s.number, "position": s.number - 1, "kind": s.kind,
             "day_offset": day_offset_days(s.number),
             "label": f"[blueprint {BLUEPRINT_VERSION} #{s.number}] {s.day}: {s.purpose}",
             "ref": {"version": BLUEPRINT_VERSION, "fingerprint": fp, "slot": s.number}}
            for s in SLOTS]


# What is still open, per slot, in the owner's words. The screen lists these;
# the API adds the few that depend on live settings (portrait, postal address,
# #6 video link, #14 shelf check).
OPEN_ITEMS: tuple[str, ...] = (
    "#4: sender display name 'Alan | Sterling Fence Staining', blank Reply-To, multipart and "
    "unsubscribe to verify in GHL (Chrome audit)",
    "#8: check the inspector photo text on Alan's phone once the site is pushed",
    "#3: no approved project photos yet, so #3 uses its text versions",
    "Christmas offer (through Dec 21) and New Year's offer (Dec 22-31): owner to confirm exact terms and "
    "approve both in the Promotion Manager (#9 no longer uses them)",
    "#9: cleaning crews carry the physical stain samples to every cleaning; check the picture text on "
    "Alan's phone once the site is pushed",
    "Day 0 and Day 2 have two planned touches: spacing / collision rule to approve",
    "#12: Lilly's whole-day call (task at opening, reminder 4 PM weekdays / 3 PM weekends, backup text "
    "15 min before closing if never called): reminder times to confirm",
    "#7: Alan checks the Klarna picture text on his phone once the site is pushed (the small California "
    "disclosure line at the bottom of the picture must be readable). From Dec 30 the deadline only moves to "
    "January 31 once the January extension (PR #2) is live AND the January promotion is approved in the "
    "Promotion Manager; until then #7 says December 31 through Dec 31 and is skipped after that",
    "#12: no offer has #12 call wording yet (Christmas and New Year's: none), so Lilly's call has no "
    "offer part",
    "#13: pick one past job's before + after (same job) and confirm the homeowner is OK with it",
    "#11 video version: Sterling-Day21-Owner-Message-V3.mp4 and the video email are built; they wait on "
    "Alan's full listen with sound, rights to the footage + voice clone, the disclosure line and his OK of "
    "the video email wording, then the /owner-message page live and checked on phones. The plain email is ready",
    "#14: picture texts not wired into the engine yet (three photos in one text)",
    "#15: who takes the video calls, their hours and how they're booked (owner to set)",
    "#16 (pending): approve both texts, the AI-preview label and who checks each preview",
    "#17: Alan's call list on the dashboard, his 4 PM / 3 PM reminder and the closing-time report are "
    "not built yet (same engine work as #7/#12); Alan's own alerts stay on",
    "#18: gift budget for every yes, how the $5 card is bought/sent, Lilly's gift task; 'Good morning' only before noon",
    "#19: owner's 'same neighborhood' rule; per send a real job in the next 14 days, that family's OK to use "
    "their name, someone to stop by",
    "#20: real cleaning prices, minimum fence job, profit floor, who does the cleaning, credit rules",
    "#21: picture with real comparable restore/replace numbers (the $2,400/$7,500 example is not approved)",
    "#22: Alan picks the backyard photo; #24: boot picture; #25: real reviews + photos with OK",
    "#23 / #26 (pending): final OK of the call words; #26 voicemail is new; who answers replies to Alan's #23 text",
    "#27 (proposed): approve the call, picture text and picture; write a voicemail; Day 365 vs same date next year",
    "Campaign Completed rule not approved: the sequence stops at the first step that isn't ready and never "
    "marks itself done",
    "Picture texts (#5, #8, #13, #14, #16, #21, #22, #24, #25, #27) are not wired into the engine's sender "
    "yet: they wait",
)
