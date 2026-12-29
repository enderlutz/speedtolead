# Sales Command Center, Phase 1 (2026-12-28)

Branch `sales-command-center`. Not pushed, not deployed, every switch off. Builds on [sales-command-center.md](sales-command-center.md).

## Gap report: what the brief asked for and what was there
| Brief | Found | Done |
|---|---|---|
| Three columns | One mixed queue, `backend/services/sales_desk.py` | `api/sales_board3.py`, `components/SalesBoard3.tsx`. One row per piece of work, so a customer can be in two columns |
| Specialists only in columns 1 and 2 | Amy and Lilly are both role "va"; no "closer" box is ticked | `services/sales_roles.py`. Until a box is ticked: Alan and Amy (`sales_specialists` setting). Checked on the server |
| Must-make calls after F06, F09, F11 | Those steps only send. The engine allows one open call task per customer (`followup_engine.py:1427`), so an old F02 task would swallow them | Own table, `services/va_calls.py`. One call per send that GoHighLevel accepted |
| Keep F02 and F12 | F02 is a call with a backup text after 2 open hours (`sequence_b_blueprint.py:377`, `:1086`) | Untouched. They show in the column |
| Agreed call-back must not stop follow-ups | Already true. They pause only when the customer names a day not to hear from us (`callback_reminder.py:571`) | No change |
| No form after a call | Outcomes were typed in by hand; GoHighLevel's own call result was not saved | `call_attempts` table filled by `call_poller.py`. The rep is asked only when the phone system can't say |
| Urgent specialist call-back | A `closer_handback` task existed, no place showed it | One per customer in column 2, late after 15 staffed minutes, "No time was promised" |
| Warm transfer evidence | GoHighLevel shows none | The rep taps "I transferred them", or the AI hears it. The screen says so |
| Bring back old quotes | Nothing | `services/reactivation.py`: look first, type the count, then start through the normal `enroll()` |
| Metrics | Numbers for the queue only | `services/va_numbers.py`, with "a sale after a call doesn't prove the call caused it" |

## The F02 problem
F02 is not text-only: it is a call, and the text goes out only if nobody calls in 2 open hours. Since launch 106 F02 calls were due and 91 ended in the backup text. No recorded call happened in time. The new column shows F02 as a must-make call; the timing and the words did not change.

## Rules worth knowing
- Must call: 2, 6, 9, 11, 12. Good to call: 3, 4, 5, 7, 8, 10. Never: 1, and 13 to 27.
- Order: late must, due must, newest good-to-call, then by how old the quote is.
- A newer follow-up replaces an ignored one. One call covers everything sent before it.
- Must calls are late after 24 hours and count as missed after 4 days. Good ones drop off after 7. F02 drops off when its backup text goes.
- No answer or voicemail: 10 minutes for a second try, then done. No repeat calls until the next follow-up.
- The rep is kept off a customer who has a promised call within 24 hours, an open urgent call-back, or an unanswered reply or missed call.
- Old quotes: $1,000 and up, by the package they told us, otherwise Signature. Never the highest price. Over 180 days needs a look first (`reactivation_quote_max_days`). They start 10 minutes apart from 10 AM, no Sundays or holidays.

## Read-only count on live records, Dec 28, 6 PM
| | |
|---|---|
| Calls made for the past when the switch goes on | 0. Only follow-ups sent after that minute count |
| Calls the last 24 hours would have made | 58: 26 must, 32 good to call |
| Last 7 days | 353: 132 must, 221 good, for 105 customers |
| Old quotes looked at | 1,813 |
| Could come back | 676 |
| Under $1,000 | 190 |
| Need a look | 324 over 180 days old, 28 with no price we can trust |
| Left out | 215 closed, 198 bought or booked, 103 in the follow-ups now or before, 72 asked us to stop, 7 other |
| Speed | calls 0.5 s; old quotes 10 s from a laptop |

The first two rows are the most the rep could see. Newer follow-ups replacing older ones brings it down.

## New
- Tables: `va_calls`, `call_attempts`, `reactivation_batches`. No existing table changed by Phase 1. The app creates them when it starts, so a deploy is the production migration.
- Switches, all off: `sales_board3_on` (the screen; needs `sales_desk_on`), `va_calls_on` (makes the calls), `historical_recovery_on` (already existed; allows the approve button).
- Who sees the board: Alan and Amy. A follow-up caller sees only that column, and only after being named in `followup_callers`. It is empty (Alan, Dec 28), so everybody else's On call page is unchanged.
- Settings: `sales_specialists`, `followup_callers`, `reactivation_quote_max_days`, `va_calls_from` (written by itself).
- The only follow-up wording change: F12 leaves out "one month" for brought-back old quotes.

## Tests
- Full backend: 2,480 passed, 0 failed, 9 skipped. One more test was added after that run; it passes.
- `test_va_calls.py`: 39 passed. On real PostgreSQL with extra race tests, `test_va_calls_pg.py`: 43 passed (skipped unless `SALES_PG_TEST_URL` is set).
- `npm run build` and lint: clean. Screens checked with made-up customers at 1500, 1280 and 390 wide.
- Not tested: a real GoHighLevel call from the new button, and the page on a real phone.

## Turning it on, one step at a time, each with Alan's OK
1. Deploy with every switch off. This branch also carries the queue from Dec 26, including its always-on second look before a follow-up leaves (it can only hold a message back).
2. `sales_desk_on` and `sales_board3_on`: the three columns, no follow-up calls yet.
3. `va_calls_on` in the morning. Check that the calls match the day's sent follow-ups.
4. After a good week, and after approving F02's words for old quotes and confirming GoHighLevel's old follow-ups are off: `historical_recovery_on`, starting with 10 customers.

## Turning it off
Switch off `va_calls_on` or `sales_board3_on`: the page goes back to what it was, and follow-ups never notice. Customers already brought back keep getting follow-ups, so stop those one by one or pause the follow-ups. To remove the code, revert the commit; the three tables can stay.

## Still open
- GoHighLevel gives no delivery result on texts, so "sent" means accepted, not delivered.
- F11 has not gone to anyone yet, and the first F12 calls are around Jan 9.
- The On call schedule has nobody on it after Nov 2.
- An approve that is cut off halfway stays "approving". Customers it started are left out of the next list.
