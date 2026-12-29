# Sales queue on the On call page (2026-12-26)

Built on branch `sales-command-center`. Not deployed. Every switch is off. Phase 1 of the three-column board: [sales-command-center-phase1.md](sales-command-center-phase1.md).

## What was reused
| Need | Existing code | Added |
|---|---|---|
| New leads and the 5-minute clock | `services/on_call.py` | a row in the queue |
| Call-backs | `task_follow_ups` kind `promised_callback`, `va_callbacks`, Stella reminders, `lead.callback_at` | `services/sales_callbacks.py`: window, owner, history |
| Follow-up calls (#2 and later) and the backup text | `services/followup_engine.py` | nothing changed in timing or words |
| Stages, paid, Closed lost | `sales_stage.py`, `sale_lifecycle.py`, `auto_lost.py` | outcomes call these |
| Who may be contacted | `contact_restrictions.py`, `eligibility.py` | two more reasons to wait: a reply, a holiday |
| Screen | `pages/OnCall.tsx` | a Queue tab |

Not touched: message wording, steps 13 to 27, prices, estimates, scheduling, payments, Property Care.

## Switches (`POST /api/sales-flags`, admin)
| Switch | What it does |
|---|---|
| `sales_desk_on` | the Queue tab and its endpoints |
| `sales_desk_alerts_on` | one text to Alan per missed call-back (needs `sales_desk_on`) |
| `reply_hold_on` | a customer's reply pauses the follow-ups until a person picks what happens next. Reverses the 2026-12-01 rule "a reply never pauses a sequence" |
| `email_opt_out_on` | an emailed "unsubscribe" is treated as STOP when we read it |
| `no_send_days_on` | no follow-ups on New Year's Day, Easter, July 4, Thanksgiving, Christmas. More days: `system_config` `no_send_extra_days`, for example `2026-12-31` |

Always on, no switch: right before a follow-up leaves, payment, STOP, pauses and hours are read again. It can only hold a message back.

Turn `reply_hold_on` on only with `sales_desk_on`: the queue is where a held reply is resolved.

## Dry run on real records (read-only copy, as of Dec 26, 1 PM)
| | |
|---|---|
| Rows in the queue | 104: 69 walk-throughs, 17 call-backs, 14 replies, 2 missed calls, 2 new leads |
| Past their time | 103 |
| Coming up | 24 |
| Older saved call-backs | 296: 138 missed, 83 called late, 30 still ahead, 19 bought, 12 closed, 9 asked us to stop, 3 on time, 2 called earlier than promised |
| Open reply notes | 15: 7 open customers, 8 already paid or closed |
| Open follow-up call tasks | 11: every customer was called after the task came due |
| Old hand-made tasks | 1,383, left alone |
| Speed | queue 0.4 s, numbers 0.3 s |

Call-backs from the older lists more than 14 days late sit in their own section, "Old call-backs to sort out". Nothing was written to production. No backfill has been built or run; closing old records needs a separate yes.

## Known limits
- Emails are only as fast as the inbox reader. An emailed "unsubscribe" counts from when we read it, not when it was sent.
- Whether a text was delivered is unknown: GoHighLevel's status is blank on every saved message.
- "Walked through" starts at 0%. Nobody recorded it before.
- The call-back score counts only call-backs saved in the queue.
- With nobody on the On call schedule, time limits use contact hours and work has no assigned owner.

## Steps 13 to 27: a separate decision
All 15 are off and unapproved. 103 customers would reach them. First due dates:
13 Jan 19, 14 Jan 29, 15 Feb 8, 16 Feb 23, 17 Mar 10, 18 Mar 20, 19 Apr 9, 20 May 9, 21 Jun 8, 22 Jul 8, 23 Aug 7, 24 Sep 6, 25 Oct 6, 26 Nov 5, 27 Dec 10 (2027).

Before any is turned on: read the words, check the offer is still running, check the picture, send it to ourselves, then approve one step at a time. Decide 13 by Jan 12.

## Rollback
1. Turn the switch off. The page and the follow-ups go back to what they were at the next check.
2. To remove the code, revert this branch's commits. The five new tables and `task_follow_ups.due_end` can stay; older code ignores them.
3. If `reply_hold_on` is turned off, held customers' follow-ups start again. Messages more than a day late are skipped, not sent.
