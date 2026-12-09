"""The retired 28-touch Sequence B draft (sales sprint 2026-12-01), kept ONLY
as test data for the engine's generic day-offset mechanics. It is not product
copy: the real Sequence B comes from services/sequence_b_blueprint.py."""
from services.sequence_seed import PENDING, MAIL_NOTE  # noqa: F401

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
