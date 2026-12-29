from __future__ import annotations
import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone, timedelta
from fastapi import FastAPI, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from database import init_db, get_db
from config import get_settings
import clock
from api import ghl_usage as ghl_usage_api, hours_log, job_visits, picket_tracker, staff_question, plaud, crew_line, ideas, pay_reminders, lead_from_screenshot, scoreboard, week_checkin, quick_deposit, pm_fixes, pm_shopping, call_tone, stripe_money, invoice_queue, materials, on_call, pm_calendar, bank, content, money_audit, command_center, documents, meta_ads, training_course, webhooks, leads, estimates, analytics, pdf_templates, proposals, notifications, settings, auth, fence_ai, chatbot, calls, crew, crew_app, scheduling, estimate_delays, time_logs, accounting, quickbooks, wrapped, sops, call_script, operator, followups, internal, call_list, call_dispositions, payments, training, exterior, customer_upsell, painting_upsell, permissions, estimator, daily_tasks, qb_invoices, worker_shift, video_estimate, stain_inventory, fence_photos, identity, fence_scope, branding, contacts, company_cam, property_care, hoa, crew_tasks, proposal_preview, stripe_pay, proposal_live, reviews, booking, referral
from api.training import training_ws_handler
from services.poller import poll_ghl_contacts, poll_ghl_messages
from services.call_poller import poll_ghl_call_recordings
from services.correction_escalator import check_escalations
from services.nudge import run_nudge_check
from services.weekly_reminder import run_weekly_reminder
from services.wrapped_dispatcher import run_wrapped_dispatcher
from services.sms_worker import process_pending_messages
from services.event_bus import subscribe

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)


# ── Background loop offset schedule (T1.1, 2026-05-26) ───────────────
# Five loops share a 300s cadence. If they all start at t=0 (or any
# clustered offsets), they tick at the same wall-clock minute every
# cycle and pile their GHL traffic into the same 10-second burst window
# — which is what we keep blowing through. Spread them every 60s across
# the 300s window so no two co-fire:
#   t+0    lead poller
#   t+30   contact mirror (small — ~20 requests a sweep)
#   t+60   followup engine
#   t+120  message poller
#   t+180  nudge
#   t+240  call recording poller
# Longer-cadence loops (estimate delay 600s, correction escalator 900s,
# weekly/wrapped/backfill/learning) align rarely enough that their
# offsets don't need careful spacing.

async def _poller_loop():
    """Background task: sync GHL contacts. Runs every 5 minutes (300s)."""
    while True:
        try:
            await asyncio.to_thread(poll_ghl_contacts)
        except Exception as e:
            logger.error(f"Poller error: {e}")
        await asyncio.sleep(300)


def _poll_minutes(key: str, default: int) -> int:
    """How often a safety-net check runs, from system_config (Alan,
    2026-11-13: the two rotations were ~70% of a 200k/day GHL allowance while
    fast_sync already pulls every changed conversation within a minute).
    Change the row to retune without a deploy; 5 is the floor."""
    try:
        from database import SystemConfig
        db = get_db()
        try:
            return max(5, int(SystemConfig.get(db, key, "") or default))
        finally:
            db.close()
    except Exception:  # noqa: BLE001
        return default


async def _email_sweep_loop():
    """Email replies, every 5 minutes (split out of the message rotation
    when that slowed to every 30, 2026-11-13)."""
    await asyncio.sleep(150)
    while True:
        try:
            from services.email_replies import sweep_once as email_sweep
            await asyncio.to_thread(email_sweep)
        except Exception as e:
            logger.error(f"Email reply sweep error: {e}")
        await asyncio.sleep(300)


async def _message_poller_loop():
    """Background task: pull text threads for open leads, a slice every 5 min.

    This is how texts get in. The GHL message webhook went silent in April
    2026 and this loop, written as its safety net, shipped switched off. It
    now rotates through every open lead the way the call poller does — see
    services/poller.py:poll_ghl_messages.
    """
    await asyncio.sleep(120)
    while True:
        try:
            await asyncio.to_thread(
                poll_ghl_messages,
                max_leads=get_settings().message_poller_batch,
            )
        except Exception as e:
            logger.error(f"Message poller error: {e}")
        # Safety net only: fast_sync pulls changed conversations every minute.
        await asyncio.sleep(60 * _poll_minutes("message_poller_minutes", 30))


async def _contact_mirror_loop():
    """Background task: re-mirror the GHL contact list every 5 minutes.

    The contact list is the intake now, not the pipeline. A contact with no
    opportunity card used to exist nowhere in the dashboard, so this runs on
    the same 5-minute cadence as the lead poller — a new contact appears here
    as fast as a new opportunity appears on a board, whether anyone made a
    card for them or not.

    Cheap enough to do that: ~20 GHL requests a sweep at 100 contacts a page,
    so ~5,800/day against a 200,000 cap.

    Offset t+30 — between the lead poller (t+0) and the message poller
    (t+120), so a contact that lands this cycle has its row before the
    message poller goes looking for conversations to pull.
    """
    await asyncio.sleep(30)
    while True:
        try:
            from services.contact_mirror import sync_all_locations
            await asyncio.to_thread(sync_all_locations)
        except Exception as e:
            logger.error(f"Contact mirror error: {e}")
        await asyncio.sleep(300)


NEW_CONTACT_POLL_SECONDS = 30


async def _new_contacts_loop():
    """Background task: every 30 seconds, save GHL's newest few contacts.

    The full mirror above runs every 5 minutes, so a brand-new lead could be
    missing from the dashboard for ~5½ minutes. On 2026-12-19 a new lead was
    called in that gap while the Contacts list still showed the previous
    lead on top. One GHL request per account per round (~2,900 a day for
    Sterling) against a 200,000 daily cap.
    """
    await asyncio.sleep(45)
    while True:
        try:
            from services.contact_mirror import sync_newest_all_locations
            await asyncio.to_thread(sync_newest_all_locations)
        except Exception as e:
            logger.error(f"New-contact check error: {e}")
        await asyncio.sleep(NEW_CONTACT_POLL_SECONDS)


async def _nudge_loop():
    """Background task: nudge Alan + Olga every 5 minutes about pending leads."""
    await asyncio.sleep(180)
    while True:
        try:
            await asyncio.to_thread(run_nudge_check)
        except Exception as e:
            logger.error(f"Nudge error: {e}")
        await asyncio.sleep(300)


async def _sms_worker_loop():
    """Background task: process scheduled SMS messages every 30 seconds."""
    await asyncio.sleep(10)
    while True:
        try:
            await asyncio.to_thread(process_pending_messages)
        except Exception as e:
            logger.error(f"SMS worker error: {e}")
        await asyncio.sleep(30)


async def _weekly_reminder_loop():
    """Background task: check every hour if it's Saturday morning to remind Alan."""
    await asyncio.sleep(60)
    while True:
        try:
            await asyncio.to_thread(run_weekly_reminder)
        except Exception as e:
            logger.error(f"Weekly reminder error: {e}")
        await asyncio.sleep(3600)  # Check every hour


async def _scoreboard_loop():
    """Background task: the three numbers saved every day, and the money
    check (Alan, 2026-10-29: "capture this every single day from now on")."""
    await asyncio.sleep(300)
    while True:
        try:
            from services.scoreboard import run_daily
            await asyncio.to_thread(run_daily)
        except Exception as e:
            logger.error(f"Scoreboard error: {e}")
        await asyncio.sleep(3600)


async def _calendar_delete_loop():
    """Background task: a held day deleted from Google Calendar is the same
    as Not going ahead in the Invoice Queue (Alan, 2026-10-30)."""
    await asyncio.sleep(240)
    while True:
        try:
            from api.booking import run_deleted_event_sweep
            await asyncio.to_thread(run_deleted_event_sweep)
        except Exception as e:
            logger.error(f"Calendar delete sweep error: {e}")
        await asyncio.sleep(600)


async def _morning_text_loop():
    """Background task: Alan's 7:30 AM text (2026-10-31). Once a day."""
    await asyncio.sleep(200)
    while True:
        try:
            from services.morning_text import run as morning_run
            await asyncio.to_thread(morning_run)
        except Exception as e:
            logger.error(f"Morning text error: {e}")
        await asyncio.sleep(300)


async def _forgot_checkout_loop():
    """Background task: after 9 PM, check out anyone who forgot and close the
    jobs that finished at their last photo (Alan, 2026-11-02). Hourly."""
    await asyncio.sleep(240)
    while True:
        try:
            from api.job_visits import sweep as visits_sweep
            closed = await asyncio.to_thread(visits_sweep)
            if closed:
                logger.info(f"Forgot-checkout sweep closed {len(closed)} job(s)")
        except Exception as e:
            logger.error(f"Forgot-checkout sweep error: {e}")
        await asyncio.sleep(3600)


async def _fleet_loop():
    """Background task: Bouncie truck tracker events and the 30-minute trip
    catch-up (2026-11-29, docs/fleet-bouncie.md). Every 2 minutes."""
    await asyncio.sleep(150)
    while True:
        try:
            from api.fleet import sync_tick as fleet_tick
            await asyncio.to_thread(fleet_tick)
        except Exception as e:
            logger.error(f"Fleet loop error: {e}")
        await asyncio.sleep(120)


async def _call_tone_backlog_loop():
    """Background task: starts the tone backlog at the time set in
    SystemConfig call_tone_backlog_at (Alan, 2026-10-31: 11 PM tonight)."""
    await asyncio.sleep(120)
    while True:
        try:
            from api.call_tone import backlog_tick
            await asyncio.to_thread(backlog_tick)
        except Exception as e:
            logger.error(f"Call tone backlog timer error: {e}")
        await asyncio.sleep(240)


async def _plaud_brief_loop():
    """Background task: after 9 PM Houston, Alan's nightly brief from his
    Plaud recordings (2026-10-31). Once a day; quiet days skip."""
    await asyncio.sleep(300)
    while True:
        try:
            from services.plaud_brief import tick
            await asyncio.to_thread(tick)
        except Exception as e:
            logger.error(f"Plaud brief error: {e}")
        await asyncio.sleep(600)


async def _wrapped_dispatcher_loop():
    """Background task: hourly tick that fires Saturday-morning weekly
    Wrapped SMS + last-day-of-month monthly Wrapped SMS to Alan."""
    await asyncio.sleep(120)
    while True:
        try:
            await asyncio.to_thread(run_wrapped_dispatcher)
        except Exception as e:
            logger.error(f"Wrapped dispatcher error: {e}")
        await asyncio.sleep(3600)


async def _call_recording_poller_loop():
    """Background task: check for new GHL call recordings every 10 minutes.
    Re-enabled 2026-06-08 (Sprint 4 T4.B) now that T4.A's fetcher is
    real. Gated on settings.enable_call_recording_poller so it can be
    flipped off via env var without a redeploy if Deepgram or BLOB
    ingest needs to be paused."""
    # Longer initial sleep — let the app fully warm before the first
    # poll fires through the rate-limited GHL client.
    await asyncio.sleep(240)
    while True:
        try:
            await asyncio.to_thread(poll_ghl_call_recordings)
        except Exception as e:
            logger.error(f"Call recording poller error: {e}")
        # Safety net only (was every 10 min): fast_sync pulls a call's
        # conversation within a minute and again 3 minutes later for the
        # recording.
        await asyncio.sleep(60 * _poll_minutes("call_poller_minutes", 30))


async def _transcribe_backlog_loop():
    """Background task: work through untranscribed recordings, a batch at a time.

    New calls already transcribe as they arrive. This is for the ones that
    didn't — recordings stranded by an earlier ingest bug, which could only be
    rescued by an admin remembering to press a button. 1,728 of them sat there
    for three months because nobody did.

    Transcript only, no Claude: Deepgram is fractions of a cent per call, and
    the analysis half is what exhausted the API credits last time. Paced, and
    a free no-op once the backlog is empty.
    """
    await asyncio.sleep(300)
    while True:
        settings = get_settings()
        if settings.enable_transcribe_backlog_drain:
            try:
                from services.call_poller import (
                    transcribe_backlog, get_transcribe_backlog_status,
                )
                if not get_transcribe_backlog_status().get("running"):
                    result = await asyncio.to_thread(
                        transcribe_backlog,
                        limit=settings.transcribe_backlog_batch,
                        transcribe_only=True,
                    )
                    if result.get("total"):
                        logger.info(
                            f"[transcribe drain] {result.get('transcribed', 0)} done, "
                            f"{result.get('remaining', 0)} left"
                        )
            except Exception as e:
                logger.error(f"Transcribe backlog drain error: {e}")
        await asyncio.sleep(get_settings().transcribe_backlog_interval_seconds)


async def _objection_scan_loop():
    """Background task: tag objections in new customer texts and calls.

    The live pass reads what arrived after the scanner first ran, under a
    daily cap — AI analysis has exhausted the API credit before. The
    whole-history pass (backfill_once) works through everyone older, then
    stops."""
    await asyncio.sleep(240)
    while True:
        try:
            from services.objections import backfill_once, sweep_once
            result = await asyncio.to_thread(sweep_once)
            if result.get("leads"):
                logger.info(f"[objections] {result['leads']} leads scanned, {result.get('found', 0)} objections")
            # Then a chunk of the whole-history pass, in the same loop so the
            # two never read the same lead at once. While it has work it
            # runs back to back; once done the loop returns to its interval.
            back = await asyncio.to_thread(backfill_once)
            if back.get("leads"):
                logger.info(f"[objections backfill] {back['leads']} leads, {back.get('found', 0)} objections")
                await asyncio.sleep(5)
                continue
        except Exception as e:
            logger.error(f"Objection scan error: {e}")
        await asyncio.sleep(get_settings().objection_scan_interval_seconds)


async def _intent_extraction_loop():
    """Background task: read customer intent off transcripts, for open leads.

    What the customer wanted, what is blocking them, and when they asked to be
    called back — the signal the callback list ranks on. Scoped to leads still
    worth calling, because every extraction is a Claude call and a customer who
    bought in June does not need a follow-up plan.

    Short boot delay: Railway restarts the service on every variable change,
    and a 15-minute wait after each one turned a key swap into a 15-minute
    wait to find out whether the key worked.
    """
    await asyncio.sleep(120)
    while True:
        settings = get_settings()
        if settings.enable_intent_extraction_drain:
            try:
                from services.call_poller import (
                    extract_intent_backlog, get_intent_backlog_status,
                )
                if not get_intent_backlog_status().get("running"):
                    result = await asyncio.to_thread(
                        extract_intent_backlog,
                        limit=settings.intent_extraction_batch,
                    )
                    if result.get("total"):
                        logger.info(
                            f"[intent drain] {result.get('extracted', 0)} read, "
                            f"{result.get('remaining', 0)} left"
                        )
            except Exception as e:
                logger.error(f"Intent extraction drain error: {e}")
        await asyncio.sleep(get_settings().intent_extraction_interval_seconds)


async def _thread_intent_loop():
    """Background task: read customer intent off TEXT threads, for open leads.

    The same read as the call drain, off each lead's SMS thread. Only leads
    with a message newer than their last read are touched, so once the
    backlog is done a run is one cheap query, and a lead is re-read exactly
    when a new text lands. Offset behind the message poller so it has
    threads to read.
    """
    await asyncio.sleep(240)
    while True:
        settings = get_settings()
        if settings.enable_thread_intent_drain:
            try:
                from services.thread_drain import (
                    extract_thread_backlog, get_thread_backlog_status,
                )
                if not get_thread_backlog_status().get("running"):
                    result = await asyncio.to_thread(
                        extract_thread_backlog,
                        limit=settings.thread_intent_batch,
                    )
                    if result.get("total"):
                        logger.info(
                            f"[thread drain] {result.get('extracted', 0)} read, "
                            f"{result.get('remaining', 0)} left"
                        )
            except Exception as e:
                logger.error(f"Thread intent drain error: {e}")
        await asyncio.sleep(get_settings().thread_intent_interval_seconds)


async def _map_geocode_loop():
    """Background task: auto-pin new leads. Every 5 min, geocode any mappable
    lead still missing coords so the Lead Map fills in on its own — no manual
    'Re-geocode all'. force=False, newest-first, capped per pass, so steady
    state only touches fresh arrivals. Offset t+90 to spread startup load."""
    await asyncio.sleep(90)
    while True:
        try:
            from api.leads import auto_geocode_new_leads
            await asyncio.to_thread(auto_geocode_new_leads)
        except Exception as e:
            logger.error(f"Map geocode loop error: {e}")
        try:
            # New or changed addresses checked with Google (Alan, 2026-12-18).
            from services.address_check import sweep
            await asyncio.to_thread(sweep)
        except Exception as e:
            logger.error(f"Address check sweep error: {e}")
        await asyncio.sleep(300)


async def _google_reviews_loop():
    """Nightly: pull the Google reviews the proposal shows, around 4am
    Central, only when a SerpAPI key is set (services/google_reviews.py).
    First, the set pulled off the listing by hand lands whenever the file
    shipped with the code is new or changed."""
    from services import google_reviews as gr

    await asyncio.sleep(90)
    try:
        def _seed():
            db = get_db()
            try:
                return gr.seed_if_changed(db)
            finally:
                db.close()
        seeded = await asyncio.to_thread(_seed)
        if seeded:
            logger.info(f"[GOOGLE REVIEWS] loaded the pulled set — {seeded}")
    except Exception as e:
        logger.error(f"Google reviews seed error: {e}")
    await asyncio.sleep(330)
    # The count once on start, so a deploy brings it up to date.
    if not gr.configured() and gr.counts_configured():
        try:
            def _first():
                db = get_db()
                try:
                    return gr.refresh_counts(db)
                finally:
                    db.close()
            logger.info(f"[GOOGLE REVIEWS] counts — {await asyncio.to_thread(_first)}")
        except Exception as e:
            logger.error(f"Google reviews counts error: {e}")
    while True:
        try:
            cst_now = clock.now_ct()
            nxt = cst_now.replace(hour=4, minute=0, second=0, microsecond=0)
            if cst_now >= nxt:
                nxt = nxt + timedelta(days=1)
            await asyncio.sleep(max(60, (nxt - cst_now).total_seconds()))
            if not gr.configured():
                # No SerpAPI: just the rating and count off the listing.
                if gr.counts_configured():
                    def _counts():
                        db = get_db()
                        try:
                            return gr.refresh_counts(db)
                        finally:
                            db.close()
                    out = await asyncio.to_thread(_counts)
                    logger.info(f"[GOOGLE REVIEWS] counts — {out}")
                continue

            def _run():
                db = get_db()
                try:
                    return gr.refresh(db)
                finally:
                    db.close()

            out = await asyncio.to_thread(_run)
            logger.info(f"[GOOGLE REVIEWS] refreshed — {out}")
        except Exception as e:
            logger.error(f"Google reviews loop error: {e}")
            await asyncio.sleep(3600)


async def _qb_reconcile_loop():
    """Background task: nightly QB reconciliation pass (W3, 2026-06-08).

    The QB webhook is the primary push path that marks jobs + deposits
    paid. This loop is the safety net for missed webhooks — it walks
    every outstanding invoice in the local DB, pulls QB's view of each,
    and applies the same logic the webhook does. Idempotent.

    Schedule: roughly every 24h with a long initial sleep so the cron
    doesn't race the app's first request. We compute a delay-until-3am
    rather than running on a fixed offset so the pass lands during
    Texas overnight regardless of when the deploy happened.

    Mock mode → the service no-ops. Disabling the flag in config also
    no-ops without a redeploy."""
    from services.qb_reconcile import reconcile_all

    # Stagger start so this never races other startup work.
    await asyncio.sleep(300)
    while True:
        try:
            # Find the next 3am Central. Real DST handling via clock, so this
            # doesn't drift an hour twice a year.
            cst_now = clock.now_ct()
            next_3am_cst = cst_now.replace(hour=3, minute=0, second=0, microsecond=0)
            if cst_now >= next_3am_cst:
                next_3am_cst = next_3am_cst + timedelta(days=1)
            delay_seconds = max(60, (next_3am_cst - cst_now).total_seconds())
            await asyncio.sleep(delay_seconds)

            def _run_reconcile():
                db = get_db()
                try:
                    return reconcile_all(db)
                finally:
                    db.close()

            stats = await asyncio.to_thread(_run_reconcile)
            logger.info(f"[QB RECONCILE CRON] completed — {stats}")
        except Exception as e:
            logger.error(f"QB reconcile poller error: {e}")
            # On error, sleep an hour and try again so we don't spin tight.
            await asyncio.sleep(3600)


async def _hoa_worker_loop():
    """Every 5 minutes: HOA reconcile -> replies -> gated sends. Each tick is
    a no-op unless every HOA switch and readiness item is on (Phase 2D)."""
    from services import hoa_worker

    await asyncio.sleep(600)
    while True:
        try:
            def _run():
                db = get_db()
                try:
                    return hoa_worker.tick(db)
                finally:
                    db.close()

            out = await asyncio.to_thread(_run)
            if out.get("send", {}).get("ran") or out.get("inbound", {}).get("ran"):
                logger.info(f"[HOA WORKER] {out}")
        except Exception as e:
            logger.error(f"HOA worker error: {type(e).__name__}")
        await asyncio.sleep(300)


async def _bank_sync_loop():
    """Daily: pull the connected banks from Plaid and sort the new lines,
    around 5am Central (after the QB reconcile at 3 and the reviews at 4).
    Does nothing until Plaid is set up and a bank is connected."""
    from services import bank as bank_svc
    from services import plaid_client

    await asyncio.sleep(420)
    while True:
        try:
            cst_now = clock.now_ct()
            nxt = cst_now.replace(hour=5, minute=0, second=0, microsecond=0)
            if cst_now >= nxt:
                nxt = nxt + timedelta(days=1)
            await asyncio.sleep(max(60, (nxt - cst_now).total_seconds()))
            if not plaid_client.is_configured():
                continue

            def _run():
                db = get_db()
                try:
                    return bank_svc.sync_all(db)
                finally:
                    db.close()

            out = await asyncio.to_thread(_run)
            logger.info(f"[BANK SYNC] {out}")
        except Exception as e:
            logger.error(f"Bank sync loop error: {type(e).__name__}")
            await asyncio.sleep(3600)


async def _correction_escalator_loop():
    """Background task: SMS Alan when a customer correction request has been
    sitting unresolved for > 24 hours. Checks every 15 minutes."""
    await asyncio.sleep(180)  # Stagger after other startup tasks
    while True:
        try:
            await asyncio.to_thread(check_escalations)
        except Exception as e:
            logger.error(f"Correction escalator error: {e}")
        await asyncio.sleep(900)  # Every 15 minutes


async def _estimate_delay_loop():
    """Background task: detect leads that have crossed 24h without an estimate
    and auto-resolve any whose estimates have since gone out. Every 10 min."""
    from api.estimate_delays import detect_and_record_delays, auto_resolve_delays
    from database import get_db as _get_db
    await asyncio.sleep(240)  # Stagger after other startup tasks
    while True:
        try:
            def _tick():
                db = _get_db()
                try:
                    detect_and_record_delays(db)
                    auto_resolve_delays(db)
                finally:
                    db.close()
            await asyncio.to_thread(_tick)
        except Exception as e:
            logger.error(f"Estimate delay detector error: {e}")
        await asyncio.sleep(600)  # Every 10 minutes


async def _stuck_payment_loop():
    """Text Alan when a customer tapped Pay and nothing came through in 10
    minutes (Jeff, 2026-10-16). Every 2 minutes."""
    from services.stuck_payments import check as _check
    from database import get_db as _get_db
    await asyncio.sleep(200)
    while True:
        try:
            def _tick():
                db = _get_db()
                try:
                    _check(db)
                finally:
                    db.close()
            await asyncio.to_thread(_tick)
        except Exception as e:
            logger.error(f"Stuck payment check error: {e}")
        await asyncio.sleep(120)


async def _video_capture_reminder_loop():
    """FenceScope: nudge customers who got a video-capture link but never
    submitted (24h, then 72h), then auto-route to the estimator (>=96h). Each
    step fires once per lead — throttled to avoid the old nudge-spam. Every
    30 min."""
    from services.video_estimate_capture import run_video_capture_reminders
    await asyncio.sleep(420)  # stagger well after boot
    while True:
        try:
            res = await asyncio.to_thread(run_video_capture_reminders)
            if res and any(res.values()):
                logger.info(f"FenceScope reminders: {res}")
        except Exception as e:
            logger.error(f"Video-capture reminder loop error: {e}")
        await asyncio.sleep(1800)  # every 30 minutes


async def _sales_outbox_loop():
    """Every minute: send queued Sterling Sales card changes to GHL (a paid
    deposit moves the card to Closed Won; a changed job total, e.g. extras on
    the final invoice, updates its value). Sends only while the
    sales_outbox_sender_on and ghl_opportunity_sync_on switches are on
    (Alan 2026-12-12, Kevin Clark's card stayed on Estimate Presented)."""
    from services.sales_outbox import tick as sales_outbox_tick
    await asyncio.sleep(50)
    while True:
        try:
            await asyncio.to_thread(sales_outbox_tick)
        except Exception as e:
            logger.error(f"Sales outbox tick error: {e}")
        await asyncio.sleep(60)


async def _on_call_loop():
    """Every minute: overnight leads to whoever is on at 8 AM, first calls
    spotted in GHL, and Alan's text when 5 minutes pass with no call."""
    from services.on_call import tick as on_call_tick
    await asyncio.sleep(45)
    while True:
        try:
            await asyncio.to_thread(on_call_tick)
        except Exception as e:
            logger.error(f"On-call tick error: {e}")
        try:
            from services.sales_desk import tick as sales_desk_tick  # does nothing until sales_desk_on
            await asyncio.to_thread(sales_desk_tick)
        except Exception as e:
            logger.error(f"Sales desk tick error: {e}")
        try:
            from services.va_calls import tick as va_calls_tick  # does nothing until va_calls_on
            await asyncio.to_thread(va_calls_tick)
        except Exception as e:
            logger.error(f"Follow-up calls tick error: {e}")
        await asyncio.sleep(60)


async def _stella_loop():
    """Stella, the AI Sales Manager: every 2 minutes she reads new customer
    texts into their profiles and, at 5:30 PM, checks every new lead has a
    price. Her call reviews run inside the call pipeline. See services/stella.py."""
    from database import get_db as _gdb
    from services import stella
    await asyncio.sleep(90)
    while True:
        db = _gdb()
        try:
            r = await asyncio.to_thread(stella.tick, db)
            if r and any(v for v in r.values() if v and v != {"texts": 0}):
                logger.info(f"[stella] {r}")
        except Exception as e:
            logger.error(f"Stella tick error: {e}")
        finally:
            db.close()
        await asyncio.sleep(120)


async def _pm_loop():
    """David, the Project Manager: every 5 minutes, and at 9 PM Houston he texts
    Alan the job check (tomorrow's crew, colours and stain; today's photos,
    check-outs and hours; jobs waiting on his OK; customers left on read).
    See services/project_manager.py."""
    from database import get_db as _gdb
    from services import project_manager
    await asyncio.sleep(120)
    while True:
        db = _gdb()
        try:
            r = await asyncio.to_thread(project_manager.tick, db)
            if r:
                logger.info(f"[pm] {r}")
        except Exception as e:
            logger.error(f"Project Manager tick error: {e}")
        finally:
            db.close()
        await asyncio.sleep(300)


async def _fast_sync_loop():
    """Every minute: who had a call or text since the last look (one GHL
    search), call-backs coming up, call-back times read from new calls and
    texted to whoever's on. See services/fast_sync.py."""
    from database import get_db as _gdb
    from services import fast_sync
    await asyncio.sleep(30)
    while True:
        db = _gdb()
        try:
            r = await asyncio.to_thread(fast_sync.minute, db)
            if any(r.values()):
                logger.info(f"[fast sync] {r}")
        except Exception as e:
            logger.error(f"Fast sync error: {e}")
        finally:
            db.close()
        await asyncio.sleep(60)


async def _fast_pull_worker():
    """Pulls the queued customers as they come due, a few seconds apart."""
    from services import fast_sync
    await asyncio.sleep(35)
    while True:
        try:
            await asyncio.to_thread(fast_sync.run_due)
        except Exception as e:
            logger.error(f"Fast pull error: {e}")
        await asyncio.sleep(3)


async def _followup_engine_loop():
    """Background task: advance due follow-up runs every 5 minutes.
    Master-toggle gated — exits fast when off."""
    from services.followup_engine import tick as followup_tick
    # Offset = 60s within the shared 300s window (see T1.1 schedule
    # above). 300s used to be the offset, which after the first cycle
    # aligned perfectly with the lead poller (t=0 + 300 = 300) — the
    # single worst collision in the pre-fix layout.
    await asyncio.sleep(60)
    while True:
        try:
            await asyncio.to_thread(followup_tick)
        except Exception as e:
            logger.error(f"Follow-up engine tick error: {e}")
        await asyncio.sleep(300)


async def _fence_age_warm_loop():
    """Background task (follow-up 3, 2026-12-13): read every approved finished
    job's fence age 2 minutes after boot, then every 6 hours, so the ages are
    ready before follow-up 3 needs them. Kept reads cost nothing."""
    await asyncio.sleep(120)
    while True:
        try:
            def _run():
                from database import get_db
                from services.project_examples import warm_job_ages
                db = get_db()
                try:
                    return warm_job_ages(db)
                finally:
                    db.close()
            result = await asyncio.to_thread(_run)
            logger.info(f"Fence age warm-up: {result}")
        except Exception as e:
            logger.warning(f"Fence age warm-up error: {e}")
        await asyncio.sleep(6 * 3600)


async def _followup_backfill_loop():
    """Background task: every ~4 weeks, scan for leads stranded in a
    stage-triggered sequence's target stage without ever having been
    enrolled. Auto-enrolls them so legacy leads (in stage before
    sequence activation) eventually get the nurture treatment.

    Designed to prevent the "Alan flips P06 on, 50 leads already in
    LTN never get a single nurture text" failure mode without
    requiring admin to remember a manual backfill step."""
    from services.followup_engine import backfill_stage_triggered_sequences
    # Run once 10 minutes after boot so first deploy picks up the
    # backlog right away, then settle into the ~monthly cadence.
    await asyncio.sleep(600)
    while True:
        try:
            await asyncio.to_thread(backfill_stage_triggered_sequences)
        except Exception as e:
            logger.error(f"Follow-up backfill loop error: {e}")
        await asyncio.sleep(28 * 24 * 3600)  # 4 weeks


async def _sales_b_enroll_loop():
    """Background task (sprint 2026-12-01, BE3): dashboard-owned leads whose
    estimate day 0 is over get enrolled in Sequence B. Every 15 minutes;
    does nothing for GHL-owned leads (dashboard_owns_new_leads off)."""
    await asyncio.sleep(240)
    while True:
        try:
            from services.sales_stage import enroll_due_b_tick
            await asyncio.to_thread(enroll_due_b_tick)
        except Exception as e:
            logger.warning(f"enroll_due_b loop: {e}")
        await asyncio.sleep(900)


async def _followup_learning_loop():
    """Background task: weekly pattern analysis. Cheap because it only
    runs once every 24h and writes thoughts only when anomalies clearly
    exceed thresholds. Quiet until enough volume accumulates."""
    from services.followup_learning import run_weekly_analysis
    await asyncio.sleep(3600)  # 1h after boot
    while True:
        try:
            await asyncio.to_thread(run_weekly_analysis)
        except Exception as e:
            logger.error(f"Follow-up learning error: {e}")
        await asyncio.sleep(24 * 3600)  # Daily — quick scan, only publishes when signal is real


# Flips to True once the database is set up. /ready answers 503 until then, and
# Railway's healthcheck points at /ready, so a new deploy only takes traffic
# when it can actually serve it; the old one keeps serving meanwhile (rolling
# deploy, Fragne 2026-11-21: no pause when we deploy).
_db_ready = False


async def _async_db_init():
    """Run DB init + seed in a background thread so lifespan doesn't block
    uvicorn from serving /health. If Supabase is briefly unreachable, we
    retry instead of crashing the container at boot. Endpoints that need DB
    will fail fast (per request) until init succeeds — but /health stays
    responsive so Railway's healthcheck passes."""
    delay = 2
    for attempt in range(1, 7):
        try:
            await asyncio.to_thread(init_db)
            await asyncio.to_thread(auth.seed_default_users)
            await asyncio.to_thread(auth.seed_fragned_user)
            await asyncio.to_thread(auth.seed_eduardo_user)
            await asyncio.to_thread(auth.seed_edward_user)
            await asyncio.to_thread(auth.seed_brent_user)
            await asyncio.to_thread(auth.seed_emmanuel_user)
            await asyncio.to_thread(auth.seed_neo_user)
            await asyncio.to_thread(auth.migrate_neo_visits_to_emmanuel)
            await asyncio.to_thread(auth.seed_olga_estimator_access)
            await asyncio.to_thread(auth.seed_geoconda_user)
            await asyncio.to_thread(auth.seed_anna_moran_user)
            # One-time historical revenue: the May 2026 payment links Alan
            # collected before he started invoicing. Idempotent, and skips
            # anything the QuickBooks sync already covers.
            await asyncio.to_thread(qb_invoices.backfill_may_2026_payment_links)
            # Backfill dashboard-link notes for any A/B leads that entered past
            # the intake stage and never got one. Idempotent — cheap no-op once
            # all leads are covered. Off-thread so it never blocks boot.
            try:
                from services.notifications import backfill_missing_dashboard_link_notes
                await asyncio.to_thread(backfill_missing_dashboard_link_notes)
            except Exception as bf_err:
                logger.warning(f"Dashboard-link backfill skipped: {bf_err}")
            # Pre-warm the 16MB PDF template into module-level RAM so the
            # first customer-facing request after deploy doesn't pay the
            # cold-start tax (BLOB transfer + the retry-with-sleep loop in
            # template_cache._reload_template). Off-thread so we don't
            # block the event loop during the (network-bound) load.
            try:
                from services.template_cache import get_template
                await asyncio.to_thread(get_template)
            except Exception as warm_err:
                logger.warning(f"PDF template prewarm skipped (will lazy-load on first request): {warm_err}")
            try:
                from services.followup_engine import (
                    seed_test_sequence,
                    seed_p1_sterling_estimate_sent,
                    seed_p0_sterling_intake,
                    seed_p03_address_confirmation,
                    seed_u01_manual_move_to_ltn,
                    seed_p06_long_term_nurture,
                    seed_external_workflow_shells,
                )
                await asyncio.to_thread(seed_test_sequence)
                await asyncio.to_thread(seed_p1_sterling_estimate_sent)
                await asyncio.to_thread(seed_p0_sterling_intake)
                await asyncio.to_thread(seed_p03_address_confirmation)
                await asyncio.to_thread(seed_u01_manual_move_to_ltn)
                await asyncio.to_thread(seed_p06_long_term_nurture)
                await asyncio.to_thread(seed_external_workflow_shells)
            except Exception as seed_err:
                logger.warning(f"Follow-up sequence seed skipped: {seed_err}")
            logger.info("Database initialized")
            global _db_ready
            _db_ready = True
            return
        except Exception as e:
            logger.error(f"DB init attempt {attempt} failed: {e}")
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)
    logger.error("DB init giving up after 6 attempts — endpoints will keep retrying via get_db()")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Before anything else. A backend that silently serves UTC dates as if
    # they were Houston dates is worse than one that refuses to start, so this
    # raises and fails the healthcheck rather than degrading quietly.
    clock.assert_timezone_ok()
    logger.info(clock.startup_line())

    init_task = asyncio.create_task(_async_db_init())
    # Local development (run-local.sh): serve the API, start none of the loops.
    if not get_settings().enable_background_workers:
        logger.warning("Background workers are OFF (ENABLE_BACKGROUND_WORKERS=0)")
        yield
        init_task.cancel()
        return
    poller = asyncio.create_task(_poller_loop())
    # T2.2: Message poller is now a fallback for the InboundMessage
    # webhook (api/webhooks.py POST /webhook/ghl/message) — which went silent
    # in April 2026 while this stayed off "until the webhook ever stops
    # firing". Default ON since 2026-09-09; the webhook still dedupes
    # against it by ghl_message_id when it does deliver.
    msg_poller = None
    if get_settings().enable_message_poller:
        msg_poller = asyncio.create_task(_message_poller_loop())
        logger.info("Message poller enabled")
    email_sweep_loop = asyncio.create_task(_email_sweep_loop())  # noqa: F841
    # Mirrors the whole GHL contact list into `contacts` (and gives every
    # contact an inert lead row) so the message and call pollers can reach
    # people who never had an opportunity card — 469 of 1,972 on 2026-09-29.
    contact_mirror = asyncio.create_task(_contact_mirror_loop())
    new_contacts = asyncio.create_task(_new_contacts_loop())
    objection_scan = asyncio.create_task(_objection_scan_loop())
    sms_worker = asyncio.create_task(_sms_worker_loop())
    weekly = asyncio.create_task(_weekly_reminder_loop())
    on_call_loop = asyncio.create_task(_on_call_loop())  # noqa: F841 — runs for the app's life
    sales_outbox_loop = asyncio.create_task(_sales_outbox_loop())  # noqa: F841
    fast_sync_loop = asyncio.create_task(_fast_sync_loop())  # noqa: F841
    calendar_delete_loop = asyncio.create_task(_calendar_delete_loop())  # noqa: F841
    plaud_brief_loop = asyncio.create_task(_plaud_brief_loop())  # noqa: F841
    morning_text_loop = asyncio.create_task(_morning_text_loop())  # noqa: F841
    forgot_checkout_loop = asyncio.create_task(_forgot_checkout_loop())  # noqa: F841
    fleet_loop = asyncio.create_task(_fleet_loop())  # noqa: F841
    tone_backlog_loop = asyncio.create_task(_call_tone_backlog_loop())  # noqa: F841
    fast_pull = asyncio.create_task(_fast_pull_worker())  # noqa: F841
    wrapped_loop = asyncio.create_task(_wrapped_dispatcher_loop())
    scoreboard_loop = asyncio.create_task(_scoreboard_loop())  # noqa: F841 — runs for the app's life
    # Sprint 4 T4.B (2026-06-08). Call recording poller re-enabled now
    # that T4.A's GHL fetcher is shipping. Gated on the config flag so
    # it can be turned off without redeploying. Default: ON.
    call_poller = None
    if get_settings().enable_call_recording_poller:
        call_poller = asyncio.create_task(_call_recording_poller_loop())
    # Backlog drains (2026-09-08). New calls have always transcribed on
    # arrival; these two catch up the ones that didn't, so a stranded
    # recording no longer needs a human to notice it and press a button.
    transcribe_drain = None
    if get_settings().enable_transcribe_backlog_drain:
        transcribe_drain = asyncio.create_task(_transcribe_backlog_loop())
    intent_drain = None
    if get_settings().enable_intent_extraction_drain:
        intent_drain = asyncio.create_task(_intent_extraction_loop())
    thread_drain = None
    if get_settings().enable_thread_intent_drain:
        thread_drain = asyncio.create_task(_thread_intent_loop())
    # W3 (2026-06-08). Nightly QB reconciliation safety net. Catches any
    # invoice payments that arrived but whose webhook delivery failed.
    # Mock mode no-ops at the service level. Default: ON.
    qb_reconcile = None
    if get_settings().enable_qb_reconcile_poller:
        qb_reconcile = asyncio.create_task(_qb_reconcile_loop())
        google_reviews_task = asyncio.create_task(_google_reviews_loop())
    correction_escalator = asyncio.create_task(_correction_escalator_loop())
    delay_detector = asyncio.create_task(_estimate_delay_loop())
    followup_engine = asyncio.create_task(_followup_engine_loop())
    stella_task = asyncio.create_task(_stella_loop())
    pm_task = asyncio.create_task(_pm_loop())
    followup_learning = asyncio.create_task(_followup_learning_loop())
    followup_backfill = asyncio.create_task(_followup_backfill_loop())
    fence_age_warm = asyncio.create_task(_fence_age_warm_loop())  # noqa: F841 — runs for the app's life
    sales_b_enroll = asyncio.create_task(_sales_b_enroll_loop())  # noqa: F841 — runs for the app's life
    map_geocoder = asyncio.create_task(_map_geocode_loop())
    video_reminders = asyncio.create_task(_video_capture_reminder_loop())
    stuck_payments = asyncio.create_task(_stuck_payment_loop())
    bank_sync = asyncio.create_task(_bank_sync_loop())
    # HOA worker: not started unless HOA_WORKER_ENABLED=1 (off everywhere today).
    from services import hoa_worker as _hoa_worker
    if _hoa_worker.enabled():
        hoa_worker_task = asyncio.create_task(_hoa_worker_loop())  # noqa: F841
    # Nudge loop disabled — was spamming Alan every 5 min
    # nudger = asyncio.create_task(_nudge_loop())
    yield
    init_task.cancel()
    poller.cancel()
    if msg_poller is not None:
        msg_poller.cancel()
    contact_mirror.cancel()
    new_contacts.cancel()
    objection_scan.cancel()
    sms_worker.cancel()
    weekly.cancel()
    wrapped_loop.cancel()
    if call_poller is not None:
        call_poller.cancel()
    if transcribe_drain is not None:
        transcribe_drain.cancel()
    if intent_drain is not None:
        intent_drain.cancel()
    if thread_drain is not None:
        thread_drain.cancel()
    if qb_reconcile is not None:
        qb_reconcile.cancel()
    correction_escalator.cancel()
    delay_detector.cancel()
    followup_engine.cancel()
    stella_task.cancel()
    pm_task.cancel()
    followup_learning.cancel()
    followup_backfill.cancel()
    map_geocoder.cancel()
    video_reminders.cancel()
    stuck_payments.cancel()
    bank_sync.cancel()


app = FastAPI(title="Sterling Fence Staining", lifespan=lifespan)

# CORS — explicit origin list (wildcard + credentials is invalid per spec)
_settings = get_settings()
origins = [
    "https://admin.atpressurewash.com",
    "https://proposal.atpressurewash.com",
]
# Add frontend/proposal URLs from env. PROPOSAL_BASE_URL may list several
# addresses, comma separated (config.proposal_bases).
from config import proposal_bases as _proposal_bases  # noqa: E402
for extra in [_settings.frontend_url, *_proposal_bases()]:
    extra = (extra or "").strip().rstrip("/")
    if extra and extra not in origins:
        origins.append(extra)
# Add any extra configured origins (skip wildcard)
for o in _settings.allowed_origins.split(","):
    o = o.strip()
    if o and o != "*" and o not in origins:
        origins.append(o)
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router, prefix="/api")
from api import team_device  # noqa: E402
app.include_router(team_device.router, prefix="/api")
app.include_router(permissions.router, prefix="/api")
app.include_router(estimator.router, prefix="/api")
app.include_router(webhooks.router)
app.include_router(leads.router, prefix="/api")
app.include_router(estimates.router, prefix="/api")
app.include_router(proposals.router, prefix="/api")
app.include_router(analytics.router, prefix="/api")
app.include_router(notifications.router, prefix="/api")
app.include_router(settings.router, prefix="/api")
app.include_router(pdf_templates.router, prefix="/api")
app.include_router(fence_ai.router, prefix="/api")
app.include_router(chatbot.router, prefix="/api")
app.include_router(calls.router, prefix="/api")
app.include_router(crew.router, prefix="/api")
app.include_router(crew_app.router, prefix="/api")
app.include_router(scheduling.router, prefix="/api")
app.include_router(company_cam.router, prefix="/api")
app.include_router(property_care.router, prefix="/api")
# HOA / commercial research + pipeline (2026-12-19). New tables only; no send
# worker is started: services/hoa_outreach.run_due is wired in after approval.
app.include_router(hoa.router, prefix="/api")
# Phase 2 (2026-12-21): public unsubscribe page + signed provider events.
from api import hoa_public as _hoa_public  # noqa: E402
app.include_router(_hoa_public.router, prefix="/api")
app.include_router(crew_tasks.router, prefix="/api")
app.include_router(pm_calendar.router, prefix="/api")
app.include_router(pm_shopping.router, prefix="/api")
app.include_router(pm_fixes.router, prefix="/api")
app.include_router(quick_deposit.router, prefix="/api")
app.include_router(call_tone.router, prefix="/api")
app.include_router(stripe_money.router, prefix="/api")
app.include_router(estimate_delays.router, prefix="/api")
app.include_router(time_logs.router, prefix="/api")
app.include_router(accounting.router, prefix="/api")
app.include_router(stain_inventory.router, prefix="/api")
app.include_router(materials.router, prefix="/api")
app.include_router(week_checkin.router, prefix="/api")
app.include_router(scoreboard.router, prefix="/api")
app.include_router(on_call.router, prefix="/api")
app.include_router(identity.router, prefix="/api")
app.include_router(fence_photos.router, prefix="/api")
app.include_router(quickbooks.router, prefix="/api")
app.include_router(wrapped.router, prefix="/api")
app.include_router(sops.router, prefix="/api")
app.include_router(call_script.router, prefix="/api")
app.include_router(operator.router, prefix="/api")
app.include_router(followups.router, prefix="/api")
app.include_router(call_list.router, prefix="/api")
app.include_router(payments.router, prefix="/api")
app.include_router(call_dispositions.router, prefix="/api")
app.include_router(daily_tasks.router, prefix="/api")
app.include_router(worker_shift.router, prefix="/api")
app.include_router(qb_invoices.router, prefix="/api")
app.include_router(training.router, prefix="/api")
app.include_router(training_course.router, prefix="/api")
app.include_router(documents.router, prefix="/api")
app.include_router(meta_ads.router, prefix="/api")
app.include_router(content.router, prefix="/api")
app.include_router(money_audit.router, prefix="/api")
app.include_router(command_center.router, prefix="/api")
app.include_router(bank.router, prefix="/api")
app.include_router(exterior.router, prefix="/api")
app.include_router(video_estimate.router, prefix="/api")
app.include_router(customer_upsell.router, prefix="/api")
app.include_router(painting_upsell.router, prefix="/api")
app.include_router(contacts.router, prefix="/api")
app.include_router(internal.router, prefix="/api")
app.include_router(fence_scope.router, prefix="/api")
app.include_router(proposal_preview.router, prefix="/api")
app.include_router(stripe_pay.router, prefix="/api")
from api import receipt_pdf  # noqa: E402 - the receipt as a PDF file
app.include_router(receipt_pdf.router, prefix="/api")
app.include_router(invoice_queue.router, prefix="/api")
app.include_router(proposal_live.router, prefix="/api")
app.include_router(booking.router, prefix="/api")
app.include_router(referral.router, prefix="/api")
app.include_router(lead_from_screenshot.router, prefix="/api")
app.include_router(pay_reminders.router, prefix="/api")
app.include_router(ghl_usage_api.router, prefix="/api")
app.include_router(ideas.router, prefix="/api")
from api import david_rules  # noqa: E402  (Documents -> David's rules, 2026-11-11)
app.include_router(david_rules.router, prefix="/api")
app.include_router(crew_line.router, prefix="/api")
app.include_router(plaud.router, prefix="/api")
app.include_router(reviews.router, prefix="/api")
app.include_router(branding.router, prefix="/api")
app.include_router(staff_question.router, prefix="/api")
app.include_router(job_visits.router, prefix="/api")
app.include_router(picket_tracker.router, prefix="/api")
from api import fleet as _fleet  # noqa: E402  (Bouncie truck trackers, 2026-11-29)
app.include_router(_fleet.router, prefix="/api")
app.include_router(hours_log.router, prefix="/api")
from api import video_page as _video_page  # noqa: E402  (Follow-up #6 video page events, 2026-12-05)
app.include_router(_video_page.router, prefix="/api")
from api import say_it as _say_it  # noqa: E402  (Listen button: say the name + address, 2026-11-11)
app.include_router(_say_it.router, prefix="/api")
from api import mcp_server as _mcp_server  # noqa: E402  (Claude app connector, no /api prefix)
app.include_router(_mcp_server.router)


# Voice training simulator WebSocket. Lives at root (not /api) because
# the browser WebSocket API can't set Authorization headers — the rep's
# JWT comes as a ?token=... query param, validated inside the handler.
@app.websocket("/ws/training/{session_id}")
async def training_ws(websocket: WebSocket, session_id: str):
    await training_ws_handler(websocket, session_id)


@app.get("/ready")
def ready():
    """Readiness for Railway's deploy healthcheck: 200 only once the database
    is set up. Until then the old deployment keeps all the traffic."""
    if not _db_ready:
        return JSONResponse({"status": "starting"}, status_code=503)
    return {"status": "ready"}


@app.get("/health")
def health():
    """Liveness, plus which integrations are actually wired up.

    Booleans only — never a key or any part of one. This is the only way to
    confirm from outside that an env var landed, without logging in or reading
    the host's variables, and "is the key actually set?" is a question that
    comes up every single time one is added.
    """
    import os as _os

    from services import ai_image
    from services import meta_ads as meta_ads_svc
    from services import plaid_client

    # Which commit is actually running. "Did it deploy yet?" has been asked
    # on nearly every change to this project and there was no way to answer
    # it from outside without logging in. Railway injects these; empty
    # locally, which is itself the answer.
    commit = (
        _os.environ.get("RAILWAY_GIT_COMMIT_SHA")
        or _os.environ.get("RAILWAY_DEPLOYMENT_ID")
        or ""
    )
    return {
        "status": "ok",
        "commit": commit[:12],
        "deployed_branch": _os.environ.get("RAILWAY_GIT_BRANCH", ""),
        "integrations": {
            "openai_images": ai_image.is_configured(),
            "ghl": bool((_os.getenv("GHL_API_KEY") or "").strip()),
            "google_maps": bool((_os.getenv("GOOGLE_MAPS_API_KEY") or "").strip()),
            "meta_ads": meta_ads_svc.is_configured(),
            "plaid": plaid_client.is_configured(),
            "storage": __import__("services.supabase_storage", fromlist=["_enabled"])._enabled(),
        },
    }


@app.get("/events")
async def sse_events():
    """Server-Sent Events stream. Pushes new_lead, estimate_sent, etc. in real-time."""
    return StreamingResponse(
        subscribe(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )


from api import sales_tasks as _sales_tasks  # noqa: E402  (closers, claims, sales tasks; sprint 2026-12-01 WS-BE1)
app.include_router(_sales_tasks.router, prefix="/api")
from api import sales_board as _sales_board  # noqa: E402  (5-column sales board; sprint 2026-12-01 WS-BE3)
app.include_router(_sales_board.router, prefix="/api")
from api import sales_ops as _sales_ops  # noqa: E402  (action queue, channel prefs, estimate quality, examples; Phase 2D)
app.include_router(_sales_ops.router, prefix="/api")
from api import sales_desk as _sales_desk  # noqa: E402  (VA work queue, call outcomes, call-backs; 2026-12-26)
app.include_router(_sales_desk.router, prefix="/api")
from api import sales_board3 as _sales_board3  # noqa: E402  (three-column command center, follow-up calls; 2026-12-28)
app.include_router(_sales_board3.router, prefix="/api")
