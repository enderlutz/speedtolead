"""Bouncie API client: OAuth sign-in, tokens, REST reads.

Checked against Bouncie's published spec (https://docs.bouncie.dev/openapi.json)
on 2026-11-29:
- Authorize: https://auth.bouncie.com/dialog/authorize with client_id,
  response_type=code, redirect_uri, optional state, optional PKCE
  (code_challenge plus code_challenge_method=S256).
- Token: POST https://auth.bouncie.com/oauth/token with a JSON body.
  grant_type is authorization_code (code, redirect_uri, code_verifier) or
  refresh_token (refresh_token). The client_id and client_secret go in the body.
  The response has access_token, refresh_token, expires_in (seconds) and
  token_type "Bearer".
- Each refresh gives a NEW refresh token, and the old one stops working at once.
  So refreshes run one at a time, and the new pair is saved before anything uses it.
- REST: https://api.bouncie.dev/v1/ with Authorization: <token>
  ("Bearer " is optional). GET /user, /vehicles (vin, imei, limit, skip), and
  /trips (imei, transaction-id, gps-format, starts-after, ends-before, with a
  window of at most 7 days).
- The sign-in is for the Bouncie ACCOUNT, not for one device. Moving the device
  to another truck needs no new sign-in.

The spec does NOT say how long a refresh token lasts ("will expire after some
time if it is not used"), give rate limits, or say what /vehicles returns past
its page. We page with limit/skip and stay well under any sensible rate.

Env (server only, never in Git): BOUNCIE_CLIENT_ID, BOUNCIE_CLIENT_SECRET,
BOUNCIE_REDIRECT_URI, BOUNCIE_WEBHOOK_KEY. Token encryption key:
FLEET_TOKEN_SECRET, falling back to the existing QB_TOKEN_SECRET. With
neither set, we refuse to save tokens (fail closed).
"""
from __future__ import annotations

import base64
import hashlib
import logging
import os
import random
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import httpx

from database import SystemConfig
from services.fleet_models import FleetIntegration

logger = logging.getLogger(__name__)

AUTHORIZE_URL = "https://auth.bouncie.com/dialog/authorize"
TOKEN_URL = "https://auth.bouncie.com/oauth/token"
API_BASE = "https://api.bouncie.dev/v1"
PROVIDER = "bouncie"
CFG_PENDING = "bouncie_pending_oauth"      # state|verifier(encrypted)|iso|who
STATE_TTL = timedelta(minutes=15)
REFRESH_EARLY = timedelta(minutes=2)
TIMEOUT = 20.0

_refresh_lock = threading.Lock()


class BouncieError(RuntimeError):
    pass


class NotConnected(BouncieError):
    pass


class TokenRefused(BouncieError):
    """Bouncie looked at our sign-in and said no. (A timeout or a 500 is not this.)"""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def config() -> dict:
    return {
        "client_id": os.getenv("BOUNCIE_CLIENT_ID", "").strip(),
        "client_secret": os.getenv("BOUNCIE_CLIENT_SECRET", "").strip(),
        "redirect_uri": os.getenv("BOUNCIE_REDIRECT_URI", "").strip(),
        "webhook_key": os.getenv("BOUNCIE_WEBHOOK_KEY", "").strip(),
    }


def missing_config() -> list[str]:
    c = config()
    names = {"client_id": "BOUNCIE_CLIENT_ID", "client_secret": "BOUNCIE_CLIENT_SECRET",
             "redirect_uri": "BOUNCIE_REDIRECT_URI", "webhook_key": "BOUNCIE_WEBHOOK_KEY"}
    out = [names[k] for k, v in c.items() if not v]
    if _fernet() is None:
        out.append("FLEET_TOKEN_SECRET (or QB_TOKEN_SECRET)")
    return out


# ── encryption at rest ────────────────────────────────────────────────

def _fernet():
    secret = (os.getenv("FLEET_TOKEN_SECRET", "") or os.getenv("QB_TOKEN_SECRET", "")).strip()
    if not secret:
        return None
    from cryptography.fernet import Fernet
    # A different key from QuickBooks even when the same secret is reused.
    key = base64.urlsafe_b64encode(hashlib.sha256(b"fleet:" + secret.encode()).digest())
    return Fernet(key)


def encrypt(value: str) -> str:
    if not value:
        return ""
    f = _fernet()
    if f is None:
        raise BouncieError("Token encryption key is not set (FLEET_TOKEN_SECRET)")
    return f.encrypt(value.encode()).decode()


def decrypt(value: str) -> str:
    if not value:
        return ""
    f = _fernet()
    if f is None:
        raise BouncieError("Token encryption key is not set (FLEET_TOKEN_SECRET)")
    return f.decrypt(value.encode()).decode()


# ── OAuth state + PKCE ────────────────────────────────────────────────

def _challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")


def build_auth_url(db, who: str) -> str:
    c = config()
    if not c["client_id"] or not c["redirect_uri"]:
        raise BouncieError("BOUNCIE_CLIENT_ID and BOUNCIE_REDIRECT_URI must be set")
    state = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(64)[:96]
    # One pending sign-in at a time: a new click replaces the last one.
    SystemConfig.set(db, CFG_PENDING, "|".join([state, encrypt(verifier), _now().isoformat(), who or ""]))
    return AUTHORIZE_URL + "?" + urlencode({
        "client_id": c["client_id"],
        "response_type": "code",
        "redirect_uri": c["redirect_uri"],
        "state": state,
        "code_challenge": _challenge(verifier),
        "code_challenge_method": "S256",
    })


def consume_state(db, provided: str) -> tuple[str, str]:
    """Check the callback's state against the one pending sign-in, then delete
    it so it can't be used twice. Returns (verifier, who). Raises on a missing,
    wrong or expired state."""
    raw = SystemConfig.get(db, CFG_PENDING, "")
    SystemConfig.set(db, CFG_PENDING, "")
    parts = raw.split("|")
    if len(parts) != 4 or not provided:
        raise BouncieError("No sign-in is waiting. Start again from the Fleet page.")
    state, verifier_enc, iso, who = parts
    if not secrets.compare_digest(state, provided):
        raise BouncieError("Sign-in check failed (state did not match). Start again.")
    try:
        started = datetime.fromisoformat(iso)
    except ValueError:
        raise BouncieError("Sign-in check failed. Start again.")
    if _now() - started > STATE_TTL:
        raise BouncieError("The sign-in took too long. Start again.")
    return decrypt(verifier_enc), who


# ── tokens ────────────────────────────────────────────────────────────

def _post_token(body: dict) -> dict:
    r = httpx.post(TOKEN_URL, json=body, headers={"Content-Type": "application/json"}, timeout=TIMEOUT)
    if r.status_code >= 400:
        # Never log the body we sent; the response can be logged, cut short.
        kind = TokenRefused if r.status_code in (400, 401, 403) else BouncieError
        raise kind(f"Bouncie token request failed ({r.status_code}): {r.text[:200]}")
    data = r.json()
    if not data.get("access_token"):
        raise BouncieError("Bouncie token response had no access token")
    return data


def _save_tokens(row: FleetIntegration, data: dict) -> None:
    row.access_token_enc = encrypt(data["access_token"])
    if data.get("refresh_token"):
        row.refresh_token_enc = encrypt(data["refresh_token"])
    try:
        secs = int(data.get("expires_in") or 0)
    except (TypeError, ValueError):
        secs = 0
    # If no lifetime comes back, treat the token as short-lived so we refresh early.
    row.access_expires_at = (_now() + timedelta(seconds=secs or 600)).isoformat()
    row.updated_at = _now().isoformat()


def integration(db) -> FleetIntegration:
    row = db.query(FleetIntegration).filter(FleetIntegration.id == PROVIDER).first()
    if row is None:
        row = FleetIntegration(id=PROVIDER, status="disconnected", updated_at=_now().isoformat())
        db.add(row)
        db.flush()
    return row


def exchange_code(db, code: str, verifier: str, who: str) -> FleetIntegration:
    c = config()
    data = _post_token({
        "client_id": c["client_id"], "client_secret": c["client_secret"],
        "grant_type": "authorization_code", "code": code,
        "redirect_uri": c["redirect_uri"], "code_verifier": verifier,
    })
    row = integration(db)
    _save_tokens(row, data)
    row.status = "connected"
    row.connected_at = _now().isoformat()
    row.connected_by = who or ""
    row.last_error = ""
    db.commit()
    try:
        me = get(db, "/user")
        row.account_user_id = str(me.get("id") or "")
        row.account_label = str(me.get("name") or "")
        db.commit()
    except Exception as e:  # sign-in still worked; the name is only nice to have
        logger.warning(f"Bouncie /user after connect failed: {e}")
    return row


def _refresh(db, row: FleetIntegration) -> None:
    """Swap the refresh token for a new pair. Only one refresh runs at a time,
    and the row is read again inside the lock so a second caller uses the pair
    the first one just saved, not the dead refresh token."""
    with _refresh_lock:
        db.refresh(row)
        if row.access_expires_at and datetime.fromisoformat(row.access_expires_at) - _now() > REFRESH_EARLY:
            return  # someone else already refreshed
        if not row.refresh_token_enc:
            row.status = "needs_reconnect"
            db.commit()
            raise NotConnected("Bouncie needs to be connected again")
        c = config()
        try:
            data = _post_token({
                "client_id": c["client_id"], "client_secret": c["client_secret"],
                "grant_type": "refresh_token", "refresh_token": decrypt(row.refresh_token_enc),
            })
        except TokenRefused as e:
            # Only a real "no" needs Alan to sign in again. If Bouncie is just
            # down, the error goes up and the next sync tries again.
            row.status = "needs_reconnect"
            row.last_error, row.last_error_at = str(e)[:300], _now().isoformat()
            db.commit()
            raise NotConnected("Bouncie needs to be connected again") from e
        _save_tokens(row, data)
        row.last_refresh_at = _now().isoformat()
        row.status = "connected"
        db.commit()


def _access_token(db, force_refresh: bool = False) -> str:
    row = integration(db)
    if row.status == "disconnected" or not row.access_token_enc:
        raise NotConnected("Bouncie is not connected")
    if force_refresh:
        row.access_expires_at = _now().isoformat()
        db.commit()
    expires = datetime.fromisoformat(row.access_expires_at) if row.access_expires_at else _now()
    if expires - _now() <= REFRESH_EARLY:
        _refresh(db, row)
    return decrypt(row.access_token_enc)


def _wait_before_retry(r, tries: int) -> float:
    """Bouncie's Retry-After when it sends one (30 s at most), else 1, 2, 4 s plus a bit of jitter."""
    try:
        asked = float((getattr(r, "headers", None) or {}).get("retry-after") or 0)
    except ValueError:
        asked = 0.0
    return min(asked, 30.0) if asked > 0 else 2 ** tries + random.random()


def _get_patiently(url: str, params: dict, headers: dict):
    """A 429 or a 5xx gets up to 3 more tries. Anything else comes straight back."""
    for tries in range(4):
        r = httpx.get(url, params=params, headers=headers, timeout=TIMEOUT)
        if (r.status_code != 429 and r.status_code < 500) or tries == 3:
            return r
        time.sleep(_wait_before_retry(r, tries))


def get(db, path: str, params: dict | None = None) -> object:
    """GET an API path. On a 401, refresh once and try once more."""
    for attempt in (0, 1):
        token = _access_token(db, force_refresh=attempt == 1)
        r = _get_patiently(f"{API_BASE}{path}", params or {},
                           {"Authorization": token, "Content-Type": "application/json"})
        if r.status_code == 401 and attempt == 0:
            continue
        if r.status_code == 401:
            row = integration(db)
            row.status = "needs_reconnect"
            row.last_error, row.last_error_at = "Bouncie said 401 after a refresh", _now().isoformat()
            db.commit()
            raise NotConnected("Bouncie needs to be connected again")
        if r.status_code >= 400:
            raise BouncieError(f"Bouncie GET {path} failed ({r.status_code}): {r.text[:200]}")
        return r.json()
    raise BouncieError("unreachable")


def disconnect(db, who: str) -> None:
    """Forget the tokens on our side. Bouncie has no revoke endpoint in its
    spec. To fully cut access, remove the user from the app's Users & Devices
    tab in the Bouncie developer portal."""
    row = integration(db)
    row.access_token_enc = row.refresh_token_enc = ""
    row.access_expires_at = ""
    row.status = "disconnected"
    row.updated_at = _now().isoformat()
    db.commit()


def list_vehicles(db) -> list[dict]:
    out: list[dict] = []
    skip = 0
    while True:
        params = {"limit": 50}
        if skip:
            params["skip"] = skip
        page = get(db, "/vehicles", params)
        if not isinstance(page, list) or not page:
            break
        out.extend(page)
        if len(page) < 50 or skip > 1000:
            break
        skip += len(page)
    return out


def list_trips(db, imei: str, starts_after: datetime, ends_before: datetime) -> list[dict]:
    """Trips for one device, walked in windows of 7 days or less (Bouncie's limit)."""
    out: list[dict] = []
    cur = starts_after
    while cur < ends_before:
        end = min(cur + timedelta(days=7) - timedelta(seconds=1), ends_before)
        page = get(db, "/trips", {
            "imei": imei, "gps-format": "polyline",
            "starts-after": cur.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "ends-before": end.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        })
        if isinstance(page, list):
            out.extend(page)
        cur = end + timedelta(seconds=1)
    return out
