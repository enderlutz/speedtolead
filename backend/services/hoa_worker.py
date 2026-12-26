"""HOA worker tick (Phase 2D, 2026-12-21). Disabled by default.

The server starts the loop only when HOA_WORKER_ENABLED=1 (unset in every
environment today). Even then, each tick is a no-op unless every send gate
in hoa_outreach.run_due is open; firing while OFF is never permission.

One tick, under a cross-process lease (one conditional UPDATE, so two
server processes or a restart overlap can't both run):
  1. settle steps left in 'sending' (never resent; uncertain = a person);
  2. read the reply mailbox (when one is approved and configured);
  3. run_due (all gates, caps reserved atomically, live checks per send).
"""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import IntegrityError

from hoa_models import HoaWorkerState
from services.hoa_eligibility import now_iso

LEASE = "send_worker_lease"
HOLDER = f"{os.getpid()}-{uuid.uuid4().hex[:8]}"


def enabled() -> bool:
    return (os.environ.get("HOA_WORKER_ENABLED") or "").strip() == "1"


def acquire(db, *, holder: str = HOLDER, ttl_seconds: int = 240, now: datetime | None = None) -> bool:
    now = now or datetime.now(timezone.utc)
    if db.get(HoaWorkerState, LEASE) is None:
        try:
            db.add(HoaWorkerState(name=LEASE, value="", holder="", expires_at="", updated_at=now_iso()))
            db.commit()
        except IntegrityError:
            db.rollback()
    exp = (now + timedelta(seconds=ttl_seconds)).isoformat()
    n = (db.query(HoaWorkerState)
         .filter(HoaWorkerState.name == LEASE,
                 (HoaWorkerState.holder == holder) | (HoaWorkerState.holder == "") |
                 (HoaWorkerState.expires_at < now.isoformat()))
         .update({"holder": holder, "expires_at": exp, "updated_at": now_iso()}, synchronize_session=False))
    db.commit()
    return n == 1


def release(db, *, holder: str = HOLDER) -> None:
    db.query(HoaWorkerState).filter(HoaWorkerState.name == LEASE, HoaWorkerState.holder == holder).update(
        {"holder": "", "expires_at": ""}, synchronize_session=False)
    db.commit()


def tick(db, *, now: datetime | None = None, transport=None, mailbox=None, lookup=None,
         holder: str = HOLDER) -> dict:
    from services import hoa_outreach as ho
    from services import hoa_replies
    now = now or datetime.now(timezone.utc)
    if not acquire(db, holder=holder, now=now):
        return {"ran": False, "why": "another worker holds the lease"}
    try:
        api = provider_api()
        if lookup is None and api is not None:
            from services import hoa_bulko
            lookup = lambda mid: hoa_bulko.lookup(api, mid)  # noqa: E731
        out = {"ran": True, "reconcile": ho.reconcile_stuck(db, now, lookup=lookup)}
        if api is not None:
            out["provider"] = _provider_sync(db, api, now)
        out["verify_jobs"] = _verify_poll(db)
        out["inbound"] = hoa_replies.ingest(db, mailbox or hoa_replies.mailbox_from_env(), now=now)
        out["send"] = ho.run_due(db, now=now, transport=transport)
        return out
    finally:
        release(db, holder=holder)


def provider_api():
    """Bulko read-only API when Bulko is the configured relay, else None."""
    from services.hoa_transport import env
    if env("HOA_SMTP_PROVIDER").lower() != "bulko" or not env("HOA_BULKO_API_KEY"):
        return None
    from services.hoa_bulko import BulkoApi
    return BulkoApi.read_only_from_env()


def _provider_sync(db, api, now) -> dict:
    """Backfill missed webhooks and annotate uncertain sends. A failure here
    never sends anything; it is only reported."""
    from services import hoa_bulko
    out = {}
    try:
        out["events"] = hoa_bulko.poll_events(db, api, now=now)
        out["uncertain"] = hoa_bulko.annotate_uncertain(db, api)
        from services.hoa_replies import _state
        day = _state(db, "bulko_suppressions_pulled")
        if day.value != now.date().isoformat():          # once a day is plenty
            out["suppressions"] = hoa_bulko.pull_suppressions(db, api)
            day.value, day.updated_at = now.date().isoformat(), now_iso()
            db.commit()
    except Exception as e:  # noqa: BLE001
        db.rollback()
        out["error"] = type(e).__name__
    return out


def _verify_poll(db) -> dict:
    """Poll already-submitted verification jobs. OFF unless the sourcing
    policy's auto_poll AND live verification are both on; never submits."""
    from services import hoa_pipeline as pl
    from services.hoa_transport import env
    try:
        key = env("HOA_BULKO_VERIFY_API_KEY")
        api = None
        if key:
            from services.hoa_bulko import BulkoApi
            api = BulkoApi(key)
        return pl.scheduled_tick(db, api)
    except Exception as e:  # noqa: BLE001
        db.rollback()
        return {"ran": False, "error": type(e).__name__}
