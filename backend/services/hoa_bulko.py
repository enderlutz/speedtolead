"""Bulko account helpers for HOA email (Phase 3, 2026-12-22). All OFF by default.

Facts used (Bulko KB + openapi.yaml, read 2026-12-22; re-check if Bulko
changes them):
  * REST base https://bulko.io/api/v1, header "Authorization: Bearer <key>".
    Keys are "full" or "read-only"; a read-only key gets 403 on any POST.
  * The SMTP relay's 250 reply carries NO provider id. Bulko matches events
    to mail by the Message-ID header WE set, which we save before sending.
  * GET /smtp/events?message_id=&since=&status=&limit= -> events with
    status queued | delivered | bounced | deferred | complained | rejected.
  * GET /suppressions -> {email, type: unsubscribed|hard_bounce|complaint|blocked}.
  * GET /account/balance -> email_credits, verify_credits (separate balance).
  * POST /verify {"email"} -> {"result": VerifyResult, "credits_left"}; status
    valid | invalid | accept_all | unknown; flags e.g. disposable, role, free.
    1 VERIFY credit per address; unknown refunded; results kept 30 days.

Two keys, two jobs (server env only, never logged or returned):
  HOA_BULKO_API_KEY         READ-ONLY key: event log, suppressions, balance.
  HOA_BULKO_VERIFY_API_KEY  FULL key, only for /verify, only after Alan's
                            written approval (hoa_validation_approval).
Nothing here sends mail, buys credits, creates webhooks or writes to Bulko.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import httpx

from services.hoa_eligibility import audit, now_iso

BASE_URL = "https://bulko.io/api/v1"
SMTP_HOST, SMTP_PORT, SMTP_TLS = "smtp.bulko.io", 587, "starttls"
EVENTS_CURSOR = "bulko_events_since"
# v2 (2026-12-25): the budget moved to a new key so code from before this
# change (which never counted refunded unknowns and knows nothing of the
# reviewer gate or the kill switch) finds NO approval after a rollback and
# cannot spend anything. The old key is written as a zero-budget tombstone.
APPROVAL_KEY = "hoa_validation_approval_v2"
LEGACY_APPROVAL_KEY = "hoa_validation_approval"
ACCEPTED_STATUSES = {"queued", "delivered", "deferred", "bounced", "complained"}


class BulkoError(Exception):
    def __init__(self, msg: str, code: str = "", status: int = 0):
        super().__init__(msg)
        self.code, self.status = code, status


def _env(name: str) -> str:
    from services.hoa_transport import env
    return env(name)


class BulkoApi:
    """Tiny GET-mostly client. `http` lets tests inject httpx.MockTransport."""

    def __init__(self, key: str, *, base_url: str = BASE_URL, http: httpx.BaseTransport | None = None,
                 timeout: float = 15.0):
        self._key = key
        self.base_url = base_url.rstrip("/")
        self._transport, self.timeout = http, timeout
        self.configured = bool(key)

    @classmethod
    def read_only_from_env(cls, http=None) -> "BulkoApi":
        return cls(_env("HOA_BULKO_API_KEY"), http=http)

    def _call(self, method: str, path: str, *, params: dict | None = None, body: dict | None = None) -> dict:
        if not self.configured:
            raise BulkoError("no Bulko API key configured", "not_configured")
        with httpx.Client(transport=self._transport, timeout=self.timeout) as c:
            r = c.request(method, self.base_url + path, params={k: v for k, v in (params or {}).items() if v not in (None, "")},
                          json=body, headers={"Authorization": f"Bearer {self._key}", "Accept": "application/json"})
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code >= 400 or data.get("success") is False:
            err = (data.get("error") or {}) if isinstance(data, dict) else {}
            # Never echo the key; Bulko's error text is short and key-free.
            raise BulkoError(str(err.get("message") or f"HTTP {r.status_code}")[:200], str(err.get("code") or ""), r.status_code)
        return data

    # ── read-only ──────────────────────────────────────────────────────
    def balance(self) -> dict:
        d = self._call("GET", "/account/balance")
        return {k: d.get(k) for k in ("email_credits", "verify_credits", "total_emails_sent")}

    def smtp_events(self, *, since: str = "", message_id: str = "", status: str = "", limit: int = 1000) -> dict:
        return self._call("GET", "/smtp/events", params={"since": since, "message_id": message_id,
                                                        "status": status, "limit": limit})

    def suppressions(self, *, page_size: int = 1000, max_pages: int = 50) -> list[dict]:
        out, offset = [], 0
        for _ in range(max_pages):
            d = self._call("GET", "/suppressions", params={"limit": page_size, "offset": offset})
            items = d.get("items") or d.get("suppressions") or []
            out += items
            if len(items) < page_size:
                break
            offset += page_size
        return out

    # ── verification: POSTs, separate FULL key ─────────────────────────
    # Bulko openapi (read 2026-12-25): POST /verify, POST /verify/jobs
    # {name, emails} -> 201 {job}; GET /verify/jobs/{id}; GET
    # /verify/jobs/{id}/results?page=&per_page= (<=1000); GET /verify/jobs
    # (last 100). 1 credit per unique address, unknown refunded, 402
    # insufficient_credits, 429 rate_limited (60/min), 503 verification_error.
    # No verification webhook and no Idempotency-Key are documented, so a job
    # is matched back by the name we give it (services/hoa_pipeline.py).
    def verify(self, email: str) -> dict:
        return self._call("POST", "/verify", body={"email": email})

    def create_verify_job(self, *, name: str, emails: list[str]) -> dict:
        return self._call("POST", "/verify/jobs", body={"name": name, "emails": list(emails)})

    def verify_job(self, job_id: str) -> dict:
        return self._call("GET", f"/verify/jobs/{job_id}")

    def verify_job_results(self, job_id: str, *, page: int = 1, per_page: int = 500) -> dict:
        return self._call("GET", f"/verify/jobs/{job_id}/results", params={"page": page, "per_page": per_page})

    def list_verify_jobs(self) -> dict:
        return self._call("GET", "/verify/jobs")


# ── Message lookup + event backfill (missed webhooks) ────────────────────

def _id_forms(message_id: str) -> list[str]:
    bare = (message_id or "").strip().strip("<>")
    return [f"<{bare}>", bare] if bare else []


def lookup(api: BulkoApi, message_id: str, *, days: int = 7) -> str:
    """For reconcile_stuck(): accepted | rejected | unknown. 'accepted' means
    Bulko has the message (queued or later), never that it was delivered."""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    seen = set()
    for mid in _id_forms(message_id):
        for e in api.smtp_events(since=since, message_id=mid, limit=100).get("events") or []:
            seen.add(str(e.get("status") or ""))
    if seen & ACCEPTED_STATUSES:
        return "accepted"
    if "rejected" in seen:
        return "rejected"
    return "unknown"


def poll_events(db, api: BulkoApi, *, now: datetime | None = None, max_pages: int = 20) -> dict:
    """Backfill delivery/bounce/complaint from Bulko's event log for OUR
    messages only, through the same code (and dedupe) as the webhook. A
    missed or late webhook can't leave a bounce unrecorded."""
    from hoa_models import HoaOutreachEvent
    from services import hoa_provider_events as pe
    from services.hoa_replies import _state
    now = now or datetime.now(timezone.utc)
    cur = _state(db, EVENTS_CURSOR)
    since = cur.value or (now - timedelta(days=3)).isoformat()
    out = {"seen": 0, "ours": 0, "applied": 0, "duplicate": 0}
    newest = ""
    d: dict = {}
    for _ in range(max_pages):
        d = api.smtp_events(since=since, limit=1000)
        events = d.get("events") or []
        for e in events:
            out["seen"] += 1
            newest = max(newest, str(e.get("updated_at") or ""))
            kind = {"delivered": "delivered", "bounced": "bounced", "complained": "complained"}.get(str(e.get("status")))
            mid = str(e.get("message_id") or "")
            if not kind or not mid:
                continue
            if not db.query(HoaOutreachEvent.id).filter(HoaOutreachEvent.mime_message_id.in_(_id_forms(mid))).first():
                continue
            out["ours"] += 1
            data = {"email": e.get("recipient"), "source": "smtp", "message_id": mid,
                    "bounce_type": e.get("bounce_type"), "smtp_code": e.get("smtp_code"), "response": e.get("smtp_response")}
            r = pe.apply_event(db, event_id=f"poll:{e.get('id')}", kind=kind, data=data,
                               created_at=str(e.get("updated_at") or ""), provider="bulko", via="poll")
            out["applied" if r.get("result") == "applied" else "duplicate"] += 1
        nxt = d.get("next_since")
        if not nxt or not events:
            break
        since = nxt
    # Next run starts at Bulko's own cursor, else at the newest event seen
    # (an overlap is harmless: every event is deduped).
    cur.value, cur.updated_at = d.get("next_since") or newest or since, now_iso()
    db.commit()
    return out


def annotate_uncertain(db, api: BulkoApi) -> dict:
    """Uncertain sends stay for a person (never resent). This only writes
    what Bulko's log says next to each one, so the person can decide."""
    from hoa_models import HoaOutreachEvent
    n = 0
    for ev in db.query(HoaOutreachEvent).filter(HoaOutreachEvent.status == "uncertain").all():
        try:
            verdict = lookup(api, ev.mime_message_id)
        except BulkoError as e:
            verdict = f"lookup failed ({e.code or e.status})"
        if (ev.provider_response or "").endswith(f": {verdict}"):
            continue                          # same answer as last time: no new note
        note = f"Bulko log check {now_iso()[:16]}: {verdict}"
        ev.provider_response = ((ev.provider_response or "") + " | " + note)[-300:]
        n += 1
    db.commit()
    return {"annotated": n}


def pull_suppressions(db, api: BulkoApi, *, by: str = "system") -> dict:
    """Bulko's suppression list -> ours. One way only (ours stays the
    stricter list; pushing to Bulko needs a full key and Alan's OK)."""
    from services.hoa_provider_events import reconcile_suppressions
    items = api.suppressions()
    return reconcile_suppressions(db, [str(i.get("email") or "") for i in items], by=by)


# ── Mailbox verification (needs Alan's written approval + budget) ────────

class VerifierStop(Exception):
    """Out of credits, rate limited, bad key: stop the whole run."""


STATUS_MAP = {"valid": "valid", "accept_all": "catch_all", "invalid": "invalid", "unknown": "unknown"}


def _ledger_used(db) -> int:
    """Credits recorded on verification jobs: a floor the approval counter
    can never go below, so editing or resetting the counter frees nothing."""
    from sqlalchemy import func

    from hoa_models import HoaVerifyJob
    return int(db.query(func.coalesce(func.sum(HoaVerifyJob.credits_charged), 0)).scalar() or 0)


def approval(db) -> dict:
    from database import SystemConfig
    row = db.get(SystemConfig, APPROVAL_KEY)
    try:
        d = json.loads(row.value) if row is not None and row.value else {}
    except ValueError:
        d = {}
    ok = bool(d.get("approved_by")) and int(d.get("max_checks") or 0) > 0
    used = max(int(d.get("used") or 0), _ledger_used(db))
    return {**d, "approved": ok, "used": used, "remaining": max(0, int(d.get("max_checks") or 0) - used) if ok else 0}


def _tombstone_legacy(db) -> None:
    from database import SystemConfig
    v = json.dumps({"approved_by": "", "max_checks": 0, "used": 0, "superseded_by": APPROVAL_KEY,
                    "note": "moved to hoa_validation_approval_v2 on 2026-12-25"})
    row = db.get(SystemConfig, LEGACY_APPROVAL_KEY)
    if row is None:
        db.add(SystemConfig(key=LEGACY_APPROVAL_KEY, value=v, updated_at=now_iso()))
    else:
        row.value, row.updated_at = v, now_iso()


def set_approval(db, *, by: str, max_checks: int, note: str) -> dict:
    """Alan's written OK to send contact emails to Bulko for checking, with
    a hard cap on how many. Raising the cap is a new approval; the count of
    checks already used always carries over (never reset)."""
    from database import SystemConfig
    if not (by or "").strip() or not (note or "").strip() or int(max_checks) <= 0:
        raise ValueError("who, a note and a positive max are required")
    row = lock_approval(db)
    cur = approval(db)
    d = {"approved_by": by, "approved_at": now_iso(), "max_checks": int(max_checks),
         "used": cur.get("used", 0), "note": note.strip()[:300]}
    if row is None:
        db.add(SystemConfig(key=APPROVAL_KEY, value=json.dumps(d), updated_at=now_iso()))
    else:
        row.value, row.updated_at = json.dumps(d), now_iso()
    _tombstone_legacy(db)
    audit(db, by, "validation_approval", "", max_checks=int(max_checks), note=note[:200])
    db.commit()
    return approval(db)


def lock_approval(db):
    """The approval row, locked until commit (SELECT ... FOR UPDATE on
    PostgreSQL; SQLite serialises writers anyway)."""
    from database import SystemConfig
    return db.query(SystemConfig).filter(SystemConfig.key == APPROVAL_KEY).with_for_update().first()


def charge(db, n: int) -> None:
    """Take n checks from the approved number, atomically. Raises
    VerifierStop when there is no approval or not enough left. The caller
    commits (the lock is held until then)."""
    row = lock_approval(db)
    ap = approval(db)
    if row is None or not ap["approved"]:
        raise VerifierStop("no written verification approval with a budget")
    if ap["remaining"] < n:
        raise VerifierStop(f"approved verification budget has {ap['remaining']} left, {n} needed")
    d = json.loads(row.value)
    d["used"] = ap["used"] + n
    row.value, row.updated_at = json.dumps(d), now_iso()


class BulkoVerifier:
    name = "bulko_verify"

    def __init__(self, db, api: BulkoApi | None = None):
        self._db = db
        self.api = api or BulkoApi(_env("HOA_BULKO_VERIFY_API_KEY"))
        self.configured = bool(self.api.configured and approval(db)["approved"])

    def remaining(self) -> int:
        return approval(self._db)["remaining"]

    def _charge(self) -> None:
        charge(self._db, 1)                   # atomic: locked row, re-checked, then committed
        self._db.commit()

    def check(self, email: str) -> tuple[str, str] | None:
        """(state, source note) or None (temporary: leave unknown, no charge)."""
        if self.remaining() <= 0:
            raise VerifierStop("approved verification budget used up")
        # Every submitted check counts against the approved number, including
        # ones Bulko refunds (unknown) and ones whose answer never arrives
        # (Alan, 12/24: "count every submitted check"). Charged BEFORE the call.
        self._charge()
        try:
            d = self.api.verify(email)
        except BulkoError as e:
            if e.status in (401, 402, 403, 429) or e.code in ("insufficient_credits", "rate_limited", "read_only_key", "unauthorized"):
                raise VerifierStop(f"Bulko verify stopped: {e.code or e.status}")
            return None                      # 503 verification_error etc.: try another day
        r = d.get("result") or {}
        status = str(r.get("status") or "unknown")
        flags = {str(f) for f in (r.get("flags") or [])}
        for b in ("disposable", "free", "role"):
            if r.get(b) is True:
                flags.add(b)
        state = STATUS_MAP.get(status, "unknown")
        if "disposable" in flags:
            state = "invalid"
        elif "free" in flags and state in ("valid", "catch_all"):
            state = "personal"               # free-mail = a person's own box: held
        note = f"bulko:{status}" + (f" flags={','.join(sorted(flags))}" if flags else "")
        return state, note


def status(db, api: BulkoApi | None = None) -> dict:
    """For the admin readiness page: what is configured (names only) and,
    if a read-only key is set, the credit balances. Never a secret."""
    api = api or BulkoApi.read_only_from_env()
    out = {"api_key_set": api.configured, "verify_key_set": bool(_env("HOA_BULKO_VERIFY_API_KEY")),
           "validation_approval": {k: v for k, v in approval(db).items() if k != "note"}}
    if api.configured:
        try:
            out["balance"] = api.balance()
        except BulkoError as e:
            out["balance_error"] = e.code or str(e.status)
    return out
