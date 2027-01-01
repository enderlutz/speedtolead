# On call

Talked through 2026-10-20 (Alan, Olga). Not built yet.

1. **When leads arrive.** Track every lead's arrival hour and weekday, going
   back through all past leads. Show the share in each time window, and
   recommend the shift schedule from it (e.g. if 6–8 AM is big, shifts start
   earlier). Let the data set the hours.
2. **A call attempt stops the timer.** Susanna Lee: we called, no answer,
   couldn't see the house. The attempt counts as the first call.
3. **Replace "Not a lead"** with what we're waiting on to reach the next step:
   their address, a video, a reply… Maybe the source (Facebook, Google) too.
4. **A "chance to close" score** that drops the longer a lead waits past 5
   minutes, from our own data. Never zero, but it shows where to put attention
   first.
5. **The VA is busy on a call when a new lead comes in.** Near the 5-minute
   mark, if the assigned person is on a live call, alert the other VA or Alan to
   take it, and show on On call that she's on a call. Needs live "on a call"
   status from GHL. No extra text to the customer: the form's automatic text
   already says we'll call soon.

## Schedule (2026-10-20)

6. **Pick any time to the minute** instead of 30-minute steps: a clean
   time picker (8:00, 8:05…), professional and easy to slide through.
7. **The week fills itself from each person's agreed schedule.** Enter each
   VA's agreed days and hours once (what was agreed when hiring); the week
   builds from that. Edits are only for no-shows and swaps.
8. **Nobody on tomorrow = alert.** Before a day starts, if 8 AM–8 PM isn't
   fully covered, alert the main VA (Alan for now) to fill the gaps.
9. **Best person on the best hours.** Once the arrival data shows the busiest
   hours, put the highest-scoring VA there. A weaker VA gets the quiet hours
   and works the "No reply yet" list.
10. The goal: Alan fully off the schedule, in phases, as VAs are hired and trained.

## Scorecard: scoring the VA (2026-10-20)

Today the Scorecard counts speed only (leads given, % called within 5 min,
average minutes). It should score from the recordings:

11. **Speed:** how fast the lead got its first call.
12. **How the call sounded:** natural or scripted/monotone; positive; attentive
    to the customer's questions; not rude, brash, bothered, rushed or forced.
13. **Followed the script to the end (the SOP):** every required step covered.
    Flag patterns, e.g. "the last 3 calls skipped financing" or "keeps saying X
    instead of Y", so we know what to coach.
14. **Outcome, tracked but not blamed:** booked the appointment, closed the
    offer, finished the whole process. A VA isn't faulted for no sale on the
    call, only for skipping steps or how they handled it.

Check first: the current call analysis reads the transcript text only. It
doesn't hear tone of voice (monotone, annoyed), so tone needs either
judgment from the words and pace, or an audio-based model.

## Replace Olga's notebook: score every call, then hand the VA the next task (2026-10-21)

Alan with Olga. Goal: no notebook. The system remembers, scores and directs.

15. **Hear the call, not just read it.** Score tone from the audio: pace
    (the script says speak slowly), monotone vs lively, talk ratio,
    interrupting, long silences. Deepgram already gives word timings, so pace,
    talk ratio and silences are cheap. Real tone (annoyed, flat, warm) needs an
    audio emotion model (Hume or similar); Claude reads text only.
16. **Grade against the real script.** The current grader
    (backend/services/call_coach_rubric.md) still says "not a sales call,
    3–5 minutes, never book". The new first-call script
    (docs/sop/first-call-script.md) is a 12–15 minute call that walks packages,
    picks a colour, books a date and sends the $250 link. Rewrite the rubric
    from the script first; every score depends on it.
17. **A score after every call, in minutes.** Recordings already arrive through
    the every-minute sync and Deepgram transcribes in under a minute. Target:
    score on the VA's screen ~2–3 minutes after hang-up, no GHL switch needed.
    Live mid-call help needs a phone system that streams audio (Twilio Media
    Streams, Dialpad, Aircall, JustCall); GHL's phone doesn't. Decide only after
    post-call scoring runs for a few weeks.
18. **Next task, one at a time.** After the score, On call shows one card: the
    highest-value thing to do now (new lead in its 5 minutes, a promised
    callback that's due, hot-then-silent, estimate never called…), ranked by
    the chance-to-close score (#4) and matched to the VA's skills. Needs Alan to
    write down each VA's skills and job.
19. **What goes in the notebook goes in the system.** Promises made on the
    call ("call me Thursday after 3", "send the colour samples") become tasks
    automatically from the transcript (call_intent already pulls callback
    phrases). Ask Olga what she writes down and make sure each kind is caught.

## Customer not listening = pause and check (Alan 2026-11-10)
When the customer goes quiet during the process explanation (no "mhm", no answers), the VA pauses: "Sir, can you hear me okay?" Questions are how we hold attention on the phone. Later: Stella flags calls where the customer barely spoke during steps 2-4 (talk share), and the VA script gets a "check they're listening" line.

## Listen button for names + addresses (Alan, 2026-11-11)
Next to the customer's name and address on the call screen, a small "Listen" button that reads it out loud, so the VA hears how to say it before dialing (Amy struggles with names and street names). Notes: browser speech (speechSynthesis) is free and instant but mispronounces some names; a better voice (e.g. a TTS API) costs a little per click. Could add a phonetic hint line (how to say a hard last name) the VA or Alan can correct once and it sticks for that customer.

## The "25 calls" number, visible to the VAs (Alan, 2026-11-11)
Define exactly what counts as one of the 25 calls (dials? connected calls? calls over X seconds? unique customers?), then show each VA a live counter of their own calls today against the target, from the GHL call records. Do after the operational fixes.

## Verified measurement before stain day (Alan, 2026-11-11)
In the measuring (fence scope) tab, a "Double-check measurement" section: Alan re-measures the fence before staining (usually during the pre-stain call), enters/draws linear feet, it multiplies by the fence height, and Save marks it the VERIFIED sq ft for that job (who + when). Editable any time (keeps history). Verified sq ft becomes the source of truth for gallons to order, crew sq-ft pay, and the P4P/coverage data; the original estimate footage stays for the record. Jobs with no verified number before stain day get flagged by David.

## What happens on a call: the outcomes we count (Alan, 2026-11-11)
Every outbound call ends in one of these. The "25 calls" counter and Stella use this list.
1. Straight to voicemail, VA leaves a voicemail.
2. Straight to voicemail, VA could leave one but doesn't.
3. Straight to voicemail, mailbox full.
4. AI call screener ("who's calling?"), VA answers, waits, then mailbox full.
5. AI call screener, VA answers, waits, then voicemail open, VA leaves a voicemail.
6. AI call screener, VA answers, waits, then the customer picks up and talks.
7. Customer answers directly.
Also seen (proposed additions): rings out with no voicemail; declined/busy; wrong or disconnected number; customer hangs up right away; call drops mid-conversation.
Counting rule: calling the same customer twice back to back (double dial, e.g. within 10 minutes) counts as ONE call. Count = unique customer attempts; "talked" = outcomes 6 and 7.
Detection idea: from the call transcript (screener phrases like "state your name", "mailbox is full", the VA's message after the beep) plus duration and is_voicemail.
DECIDED (Alan, 2026-11-11): a CALL = the VA's name reached the customer (outcomes 1, 4, 5, 6, 7). Not counted: 2, 3, 8-11, and any repeat within 10 minutes. Show each VA two live numbers: Calls (target 25) and Conversations (6 + 7). Detect by the VA's name in her side of the transcript. Next step: build the counter (on the build list).
Double dials: the group of back-to-back dials (within 10 min) is ONE call, judged by its best outcome: counts if any dial got her name across; a conversation if any dial was answered.

## Call-backs board (asked 2026-12-09, saved for later)
- A call-back a customer asked for ("call me back Thursday") does not stop the follow-up automations; they keep flowing as normal unless the customer explicitly says not to.
- The call-back still has to happen, and it should show up for the person who is supposed to make it, on a board, on the day it is due. Which board is undecided.
- Comes after the 12 follow-ups are done.
