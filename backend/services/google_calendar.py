"""
Google Calendar integration — single-account OAuth flow.

Per spec: one Google account (Alan's), one calendar holds all jobs. Role-aware
filtering is done on our side, not Google's. Workers don't see Google directly;
they see our Calendar page populated from the ScheduledJob table. The Google
event exists so Alan's personal calendar app stays in sync and so the customer
gets a real Google Calendar invite to their email.

Auth model: OAuth 2.0 Authorization Code flow.
1. Admin clicks "Connect Google" in Settings → /google/auth-url returns the
   consent URL → admin grants access → Google redirects to /google/callback
   with a `code` → we exchange `code` for {access_token, refresh_token}.
2. Refresh token persists in google_oauth_tokens table (single row, id="alan").
3. Every API call refreshes the access token if expired.
"""
from __future__ import annotations
import logging
import re
import html as _html
from datetime import datetime, timedelta, timezone
from typing import Any
import httpx
from sqlalchemy.orm import Session

from config import get_settings
from database import GoogleOAuthToken

logger = logging.getLogger(__name__)

# Google Calendar event descriptions can be HTML — events created or edited in
# the Google UI come back as "<p>…</p><br><a href>…</a>" with &amp;-style
# entities. Our modal renders the description as plain text, so the raw tags
# leak through. These turn that HTML back into clean text.
_BLOCK_TAG_RE = re.compile(r"(?i)</p\s*>|<br\s*/?>|</div\s*>|</li\s*>")
_ANY_TAG_RE = re.compile(r"<[^>]+>")


def _html_to_text(s: str) -> str:
    """Render an HTML event description as clean multi-line text: block tags
    become newlines, remaining tags are stripped, HTML entities are decoded.
    Idempotent on plain text — our own dashboard-built descriptions have no
    tags and pass through unchanged (entity-decoded only if they contain '&')."""
    if not s:
        return ""
    if "<" not in s:
        return _html.unescape(s) if "&" in s else s
    out = _BLOCK_TAG_RE.sub("\n", s)
    out = _ANY_TAG_RE.sub("", out)
    out = _html.unescape(out)
    out = re.sub(r"[ \t]+\n", "\n", out)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()

OAUTH_AUTHZ = "https://accounts.google.com/o/oauth2/v2/auth"
OAUTH_TOKEN = "https://oauth2.googleapis.com/token"
CALENDAR_BASE = "https://www.googleapis.com/calendar/v3"
# Full calendar scope (read + write all calendars and events). Previously
# we requested only `calendar.events`, but Google's scope enforcement
# tightened — `calendar.events` no longer covers reads against
# /calendarList or /calendars/{id}/events. Result was silent 403s on
# every read (live /google/events returned [] instead of erroring).
# `calendar` is the documented minimum that lets us list calendars, read
# any event, and continue creating/updating/deleting our scheduled jobs.
SCOPES = "https://www.googleapis.com/auth/calendar https://www.googleapis.com/auth/userinfo.email"

_client = httpx.Client(timeout=15)


# --- OAuth flow ---

def get_auth_url() -> str:
    s = get_settings()
    if not s.google_oauth_client_id or not s.google_oauth_redirect_uri:
        raise RuntimeError("Google OAuth not configured (set GOOGLE_OAUTH_CLIENT_ID + GOOGLE_OAUTH_REDIRECT_URI)")
    from urllib.parse import urlencode
    params = {
        "client_id": s.google_oauth_client_id,
        "redirect_uri": s.google_oauth_redirect_uri,
        "response_type": "code",
        "scope": SCOPES,
        "access_type": "offline",
        "prompt": "consent",  # force refresh-token issuance
    }
    return f"{OAUTH_AUTHZ}?{urlencode(params)}"


def handle_oauth_callback(code: str, db: Session) -> dict:
    """Exchange the authz code for tokens and persist. Returns the connected
    user info so the UI can show whose calendar is linked."""
    s = get_settings()
    r = _client.post(
        OAUTH_TOKEN,
        data={
            "code": code,
            "client_id": s.google_oauth_client_id,
            "client_secret": s.google_oauth_client_secret,
            "redirect_uri": s.google_oauth_redirect_uri,
            "grant_type": "authorization_code",
        },
    )
    r.raise_for_status()
    data = r.json()
    refresh = data.get("refresh_token")
    if not refresh:
        raise RuntimeError("Google did not return a refresh token — revoke prior consent and retry")
    access = data.get("access_token", "")
    expires_in = int(data.get("expires_in", 3600))
    expires_at = (datetime.now(timezone.utc) + timedelta(seconds=expires_in)).isoformat()

    # Identify which Google account this is
    email = ""
    try:
        ur = _client.get(
            "https://www.googleapis.com/oauth2/v2/userinfo",
            headers={"Authorization": f"Bearer {access}"},
        )
        if ur.status_code == 200:
            email = ur.json().get("email", "")
    except Exception as e:
        logger.warning(f"Google userinfo lookup failed: {e}")

    now = datetime.now(timezone.utc).isoformat()
    existing = db.query(GoogleOAuthToken).filter(GoogleOAuthToken.id == "alan").first()
    if existing:
        existing.refresh_token = refresh
        existing.access_token = access
        existing.access_token_expires_at = expires_at
        existing.connected_email = email
        existing.updated_at = now
    else:
        db.add(GoogleOAuthToken(
            id="alan",
            refresh_token=refresh,
            access_token=access,
            access_token_expires_at=expires_at,
            calendar_id="primary",
            connected_email=email,
            connected_at=now,
            updated_at=now,
        ))
    db.commit()
    return {"connected_email": email}


def disconnect(db: Session) -> bool:
    """Delete stored tokens. Calling app should also revoke at Google's end
    if it cares about cleanup (we don't, since the refresh token alone is
    useless without our client secret)."""
    existing = db.query(GoogleOAuthToken).filter(GoogleOAuthToken.id == "alan").first()
    if existing:
        db.delete(existing)
        db.commit()
        return True
    return False


def get_connection_status(db: Session) -> dict:
    existing = db.query(GoogleOAuthToken).filter(GoogleOAuthToken.id == "alan").first()
    if not existing:
        return {"connected": False, "healthy": False}
    out = {
        "connected": True,
        "email": existing.connected_email or "",
        "calendar_id": existing.calendar_id or "primary",
        "connected_at": existing.connected_at,
    }
    # A stored token row does NOT mean Google still honors it — refresh tokens
    # get revoked, and OAuth apps left in "Testing" publishing status expire
    # them every 7 days. Actually exercise the token so "Connected" reflects
    # reality; a dead token is what silently stops the calendar from pulling.
    try:
        _get_access_token(db)
        out["healthy"] = True
    except Exception as e:
        out["healthy"] = False
        out["error"] = str(e)[:300]
        logger.warning(f"Google Calendar token unhealthy — reconnect needed: {e}")
    return out


# --- Token refresh ---

def _get_access_token(db: Session) -> str:
    """Returns a valid access token, refreshing if needed. Raises if not connected."""
    tok = db.query(GoogleOAuthToken).filter(GoogleOAuthToken.id == "alan").first()
    if not tok:
        raise RuntimeError("Google Calendar not connected — admin must connect from Settings")
    # Check expiry — refresh ~60s before
    needs_refresh = True
    if tok.access_token and tok.access_token_expires_at:
        try:
            exp = datetime.fromisoformat(tok.access_token_expires_at)
            if exp > datetime.now(timezone.utc) + timedelta(seconds=60):
                needs_refresh = False
        except ValueError:
            needs_refresh = True
    if not needs_refresh:
        return tok.access_token

    s = get_settings()
    r = _client.post(
        OAUTH_TOKEN,
        data={
            "refresh_token": tok.refresh_token,
            "client_id": s.google_oauth_client_id,
            "client_secret": s.google_oauth_client_secret,
            "grant_type": "refresh_token",
        },
    )
    r.raise_for_status()
    data = r.json()
    tok.access_token = data.get("access_token", "")
    expires_in = int(data.get("expires_in", 3600))
    tok.access_token_expires_at = (datetime.now(timezone.utc) + timedelta(seconds=expires_in)).isoformat()
    tok.updated_at = datetime.now(timezone.utc).isoformat()
    db.commit()
    return tok.access_token


# --- Event CRUD ---

def _calendar_id(db: Session) -> str:
    tok = db.query(GoogleOAuthToken).filter(GoogleOAuthToken.id == "alan").first()
    return (tok.calendar_id if tok else "") or "primary"


def create_event(
    db: Session,
    *,
    job_date: str,            # YYYY-MM-DD
    arrival_time: str,        # HH:MM
    duration_hours: float,
    customer_name: str,
    customer_email: str,
    address: str,
    customer_description: str,
    timezone_str: str = "America/Chicago",
) -> tuple[str | None, str]:
    """Create a Google Calendar event. Returns (event_id, html_link). The
    customer is added as an attendee, which causes Google to send them an
    invite email. html_link is the viewable Google Calendar URL — empty
    string when create fails or the response omits it.

    `customer_description` is the description the customer sees. Internal
    details (admin notes, materials_cost) live on our DB row only — never
    on the Google event."""
    try:
        access = _get_access_token(db)
    except Exception as e:
        logger.error(f"Google Calendar create_event: token unavailable: {e}")
        return (None, "")

    start_iso = f"{job_date}T{arrival_time}:00"
    end_dt = datetime.fromisoformat(start_iso) + timedelta(hours=max(duration_hours, 1))
    end_iso = end_dt.isoformat()

    body: dict[str, Any] = {
        "summary": f"Fence Staining — {customer_name}",
        "location": address,
        "description": customer_description,
        "start": {"dateTime": start_iso, "timeZone": timezone_str},
        "end": {"dateTime": end_iso, "timeZone": timezone_str},
        # Banana / yellow — matches Alan's convention for fence-staining
        # jobs. Also keeps these events visible when the dashboard list
        # filters Google Calendar to job colors (banana + tomato only).
        "colorId": GCAL_COLOR_BANANA,
    }
    if customer_email:
        body["attendees"] = [{"email": customer_email, "displayName": customer_name}]

    cal_id = _calendar_id(db)
    try:
        r = _client.post(
            f"{CALENDAR_BASE}/calendars/{cal_id}/events",
            headers={"Authorization": f"Bearer {access}"},
            params={"sendUpdates": "all" if customer_email else "none"},
            json=body,
        )
        r.raise_for_status()
        data = r.json()
        return (data.get("id"), data.get("htmlLink", "") or "")
    except Exception as e:
        logger.error(f"Google Calendar create_event failed: {e}")
        return (None, "")


def update_event(
    db: Session,
    event_id: str,
    *,
    job_date: str | None = None,
    arrival_time: str | None = None,
    duration_hours: float | None = None,
    customer_name: str | None = None,
    address: str | None = None,
    customer_description: str | None = None,
    timezone_str: str = "America/Chicago",
) -> bool:
    if not event_id:
        return False
    try:
        access = _get_access_token(db)
    except Exception as e:
        logger.error(f"Google Calendar update_event: token unavailable: {e}")
        return False
    cal_id = _calendar_id(db)
    body: dict[str, Any] = {}
    if customer_name is not None:
        body["summary"] = f"Fence Staining — {customer_name}"
    if address is not None:
        body["location"] = address
    if customer_description is not None:
        body["description"] = customer_description
    if job_date and arrival_time:
        start_iso = f"{job_date}T{arrival_time}:00"
        end_dt = datetime.fromisoformat(start_iso) + timedelta(hours=max(duration_hours or 1, 1))
        body["start"] = {"dateTime": start_iso, "timeZone": timezone_str}
        body["end"] = {"dateTime": end_dt.isoformat(), "timeZone": timezone_str}
    if not body:
        return True
    try:
        r = _client.patch(
            f"{CALENDAR_BASE}/calendars/{cal_id}/events/{event_id}",
            headers={"Authorization": f"Bearer {access}"},
            # sendUpdates="none": the customer is NEVER emailed on an edit /
            # reschedule (2026-08-08, per Alan). Their calendar entry still
            # updates silently to the new date/time — Google just doesn't send
            # a notification email. The only email a customer ever gets is the
            # ONE initial invite from create_event.
            params={"sendUpdates": "none"},
            json=body,
        )
        r.raise_for_status()
        return True
    except Exception as e:
        logger.error(f"Google Calendar update_event failed: {e}")
        return False


def upsert_internal_event(
    db: Session,
    event_id: str | None,
    *,
    summary: str,
    description: str,
    location: str,
    job_date: str,            # YYYY-MM-DD
    start_time: str = "07:30",
    end_time: str = "15:00",
    timezone_str: str = "America/Chicago",
    color_id: str = "5",
    attendee: tuple[str, str] | None = None,
    send_updates: str = "none",
    keep_time: bool = False,
) -> tuple[str | None, str]:
    """An event on Alan's calendar: no guests while it's only held, so
    Google never emails anyone and never adds a Meet link (the booking
    invite, 2026-10-14). Once the customer has paid (Alan, 2026-10-27) the
    same event is shared with them: `attendee` = (email, name) puts them on
    it and `send_updates="all"` makes Google send the invite, so the one
    event is both Alan's and theirs. Updates the event when it still exists,
    makes it otherwise. Returns (event_id, html_link); (None, "") when
    Google isn't reachable."""
    try:
        access = _get_access_token(db)
    except Exception as e:
        logger.error(f"Google Calendar upsert_internal_event: token unavailable: {e}")
        return (None, "")
    if keep_time and event_id:
        # A time Alan set by hand in Google stays; only the day follows the
        # booking (2026-12-02).
        now = event_info(db, event_id, timezone_str)
        if now and now.get("start") and now.get("end"):
            start_time, end_time = now["start"], now["end"]
    body: dict[str, Any] = {
        "summary": summary, "location": location, "description": description,
        "start": {"dateTime": f"{job_date}T{start_time}:00", "timeZone": timezone_str},
        "end": {"dateTime": f"{job_date}T{end_time}:00", "timeZone": timezone_str},
        "colorId": color_id,
    }
    if attendee and attendee[0]:
        body["attendees"] = [{"email": attendee[0], "displayName": attendee[1] or attendee[0]}]
    params = {"sendUpdates": send_updates if attendee and attendee[0] else "none"}
    cal_id = _calendar_id(db)
    headers = {"Authorization": f"Bearer {access}"}
    try:
        if event_id:
            r = _client.patch(f"{CALENDAR_BASE}/calendars/{cal_id}/events/{event_id}",
                              headers=headers, params=params, json={**body, "status": "confirmed"})
            if r.status_code not in (404, 410):
                r.raise_for_status()
                data = r.json()
                return (data.get("id"), data.get("htmlLink", "") or "")
        r = _client.post(f"{CALENDAR_BASE}/calendars/{cal_id}/events",
                         headers=headers, params=params, json=body)
        r.raise_for_status()
        data = r.json()
        return (data.get("id"), data.get("htmlLink", "") or "")
    except Exception as e:
        logger.error(f"Google Calendar upsert_internal_event failed: {e}")
        return (None, "")


def event_info(db: Session, event_id: str, timezone_str: str = "America/Chicago") -> dict | None:
    """What a booking event looks like in Google right now: its day and
    times in Houston time (Alan, 2026-12-02: "if a Google Calendar invite
    that's tied to a booking invite gets changed, the booking gets that
    same change"). {"date": "YYYY-MM-DD", "start": "HH:MM", "end": "HH:MM"},
    or None when it's deleted, missing or Google couldn't be asked."""
    if not event_id:
        return None
    try:
        access = _get_access_token(db)
        r = _client.get(f"{CALENDAR_BASE}/calendars/{_calendar_id(db)}/events/{event_id}",
                        headers={"Authorization": f"Bearer {access}"})
    except Exception as e:
        logger.warning(f"Google Calendar event_info failed: {e}")
        return None
    if r.status_code != 200:
        return None
    data = r.json() or {}
    if data.get("status") == "cancelled":
        return None
    return parse_event_times(data, timezone_str)


def parse_event_times(data: dict, timezone_str: str = "America/Chicago") -> dict | None:
    """Day and times of a Google event in local time. All-day events have
    a day but no times."""
    from zoneinfo import ZoneInfo
    start, end = data.get("start") or {}, data.get("end") or {}
    if start.get("dateTime"):
        tz = ZoneInfo(timezone_str)
        try:
            s = datetime.fromisoformat(start["dateTime"].replace("Z", "+00:00")).astimezone(tz)
            e = datetime.fromisoformat((end.get("dateTime") or start["dateTime"]).replace("Z", "+00:00")).astimezone(tz)
        except ValueError:
            return None
        return {"date": s.strftime("%Y-%m-%d"), "start": s.strftime("%H:%M"), "end": e.strftime("%H:%M")}
    if start.get("date"):
        return {"date": start["date"][:10], "start": "", "end": ""}
    return None


def event_status(db: Session, event_id: str) -> str | None:
    """"confirmed", "cancelled" (deleted in Google Calendar; Google keeps
    the stub for a while), "gone" (404/410), or None when Google couldn't be
    asked. Used to notice an event Alan deleted by hand (2026-10-30)."""
    if not event_id:
        return None
    try:
        access = _get_access_token(db)
        r = _client.get(f"{CALENDAR_BASE}/calendars/{_calendar_id(db)}/events/{event_id}",
                        headers={"Authorization": f"Bearer {access}"})
    except Exception as e:
        logger.warning(f"Google Calendar event_status failed: {e}")
        return None
    if r.status_code in (404, 410):
        return "gone"
    if r.status_code != 200:
        return None
    return "cancelled" if (r.json() or {}).get("status") == "cancelled" else "confirmed"


def delete_event(db: Session, event_id: str) -> bool:
    if not event_id:
        return False
    try:
        access = _get_access_token(db)
    except Exception as e:
        logger.error(f"Google Calendar delete_event: token unavailable: {e}")
        return False
    cal_id = _calendar_id(db)
    try:
        r = _client.delete(
            f"{CALENDAR_BASE}/calendars/{cal_id}/events/{event_id}",
            headers={"Authorization": f"Bearer {access}"},
            # sendUpdates="none": no cancellation email to the customer when a
            # job is cancelled or an invite is retracted (2026-08-08, per Alan).
            # The event is still removed from their calendar — silently.
            params={"sendUpdates": "none"},
        )
        # 204 = success, 410 = already deleted
        if r.status_code in (204, 410):
            return True
        r.raise_for_status()
        return True
    except Exception as e:
        logger.error(f"Google Calendar delete_event failed: {e}")
        return False


# Google Calendar's named colorIds used to identify which events are jobs.
# Per spec, only banana (yellow → fence staining) and tomato (red → pressure
# washing) events are pulled into the dashboard. Everything else (personal
# events, meetings, etc.) is filtered out.
# Reference: https://developers.google.com/calendar/api/v3/reference/colors
GCAL_COLOR_BANANA = "5"   # yellow → fence staining job
GCAL_COLOR_TOMATO = "11"  # red    → pressure washing job
GCAL_COLOR_BLUEBERRY = "9"  # blue  → (was) booking held, deposit not paid yet
GCAL_COLOR_GRAPE = "3"      # purple → booking held, deposit not paid yet (Alan, 2026-10-27)
JOB_COLOR_IDS = {GCAL_COLOR_BANANA, GCAL_COLOR_TOMATO}
SERVICE_TYPE_BY_COLOR = {
    GCAL_COLOR_BANANA: "fence_staining",
    GCAL_COLOR_TOMATO: "power_washing",
}


def backfill_add_attendee_to_color(
    db: Session,
    *,
    time_min: str,            # RFC3339 datetime, e.g. "2026-05-01T00:00:00-05:00"
    time_max: str,            # RFC3339 datetime
    attendee_email: str,
    color_id: str = GCAL_COLOR_BANANA,
    send_updates: str = "none",   # "none" | "all" | "externalOnly"
) -> dict:
    """One-shot backfill: walk every event in [time_min, time_max] with
    the given colorId, and add `attendee_email` as a guest if they aren't
    already on the attendee list.

    Idempotent — already-attendees are reported under skipped_already.
    `send_updates="none"` is the safe default for past events: the
    attendee still sees the events on their calendar once added, but no
    invitation emails fire (otherwise a backfill of 30+ past events
    would flood the inbox).

    Returns:
        {
          "scanned": total events seen in the date range (any color),
          "matched_color": events that matched the color filter,
          "updated": events where the attendee was successfully added,
          "skipped_already": events where the attendee was already on the list,
          "failed": events where the PATCH errored,
          "details": [{event_id, summary, start, outcome, error?}, ...],
        }
    """
    summary = {
        "scanned": 0,
        "matched_color": 0,
        "updated": 0,
        "skipped_already": 0,
        "failed": 0,
        "details": [],
    }
    try:
        access = _get_access_token(db)
    except Exception as e:
        logger.error(f"backfill_add_attendee: token unavailable: {e}")
        summary["error"] = f"Google Calendar not connected: {e}"
        return summary

    cal_id = _calendar_id(db)
    target_email = (attendee_email or "").strip().lower()
    if not target_email:
        summary["error"] = "attendee_email is required"
        return summary

    # Paginate through all events in the date window. Google caps
    # maxResults at 250; for ~5 weeks of jobs we'd expect well under one
    # page, but the loop survives larger windows too.
    page_token: str | None = None
    while True:
        params: dict[str, Any] = {
            "timeMin": time_min,
            "timeMax": time_max,
            "singleEvents": "true",
            "orderBy": "startTime",
            "maxResults": "250",
        }
        if page_token:
            params["pageToken"] = page_token
        try:
            r = _client.get(
                f"{CALENDAR_BASE}/calendars/{cal_id}/events",
                headers={"Authorization": f"Bearer {access}"},
                params=params,
            )
            if r.status_code != 200:
                logger.warning(f"backfill list HTTP {r.status_code}: {r.text[:200]}")
                summary["error"] = f"List events failed: HTTP {r.status_code}"
                return summary
            payload = r.json()
        except Exception as e:
            logger.error(f"backfill list call failed: {e}")
            summary["error"] = f"List events errored: {e}"
            return summary

        for it in payload.get("items", []):
            summary["scanned"] += 1
            ev_color = str(it.get("colorId") or "")
            if ev_color != color_id:
                continue
            summary["matched_color"] += 1

            event_id = it.get("id", "")
            ev_summary = it.get("summary", "(no title)")
            start = it.get("start", {}) or {}
            start_iso = start.get("dateTime") or start.get("date") or ""

            existing_attendees = it.get("attendees", []) or []
            already = any(
                (a.get("email") or "").strip().lower() == target_email
                for a in existing_attendees
            )
            if already:
                summary["skipped_already"] += 1
                summary["details"].append({
                    "event_id": event_id,
                    "summary": ev_summary,
                    "start": start_iso,
                    "outcome": "skipped_already",
                })
                continue

            # PATCH the event with the merged attendees list. Google's
            # PATCH for attendees replaces the array, so we resend the
            # existing entries plus the new one.
            new_attendees = list(existing_attendees) + [{"email": target_email}]
            try:
                pr = _client.patch(
                    f"{CALENDAR_BASE}/calendars/{cal_id}/events/{event_id}",
                    headers={"Authorization": f"Bearer {access}"},
                    params={"sendUpdates": send_updates},
                    json={"attendees": new_attendees},
                )
                if pr.status_code in (200, 204):
                    summary["updated"] += 1
                    summary["details"].append({
                        "event_id": event_id,
                        "summary": ev_summary,
                        "start": start_iso,
                        "outcome": "updated",
                    })
                else:
                    summary["failed"] += 1
                    summary["details"].append({
                        "event_id": event_id,
                        "summary": ev_summary,
                        "start": start_iso,
                        "outcome": "failed",
                        "error": f"HTTP {pr.status_code}: {pr.text[:200]}",
                    })
            except Exception as e:
                summary["failed"] += 1
                summary["details"].append({
                    "event_id": event_id,
                    "summary": ev_summary,
                    "start": start_iso,
                    "outcome": "failed",
                    "error": str(e),
                })

        page_token = payload.get("nextPageToken")
        if not page_token:
            break

    return summary


def list_events(
    db: Session,
    *,
    time_min: str,
    time_max: str,
    role: str = "admin",
    worker_event_ids: set[str] | None = None,
    color_ids: set[str] | None = None,
) -> list[dict]:
    """Pull Alan's calendar events between time_min and time_max (RFC 3339
    timestamps, e.g. 2026-05-01T00:00:00Z). Returns a flat list of dicts,
    one per event. Recurring events are expanded into their instances so the
    UI doesn't need to know how to interpret recurrence rules.

    Only events colored Banana (yellow) or Tomato (red) are returned —
    Alan's convention is that those two colors mean "job" on his calendar.
    Lavender lunches, gray reminders, etc. are dropped so the dashboard
    only shows actionable work.

    Role-aware behavior:
      - role="worker": only events whose id is in `worker_event_ids` are
        returned (the caller computes this from the worker's assigned
        ScheduledJobs). Descriptions are sanitized to strip price /
        proposal URLs / sales vocabulary before being returned.
      - role="admin" / "va" (default): no worker filtering, raw description.

    Returns an empty list (not an exception) when not connected — keeps the
    page render stable."""
    try:
        access = _get_access_token(db)
    except Exception as e:
        logger.info(f"Google Calendar list_events skipped: {e}")
        return []

    cal_id = _calendar_id(db)
    try:
        # Page through EVERY event in the window. Google returns at most
        # maxResults per response and hands back a nextPageToken when there's
        # more; the old single-request version silently truncated busy months
        # (recurring events expand into many instances and count too), which
        # dropped yellow jobs past the first page. maxResults is bumped to the
        # API max (2500) so one request usually suffices, with pagination as a
        # safety net (capped at 20 pages).
        url = f"{CALENDAR_BASE}/calendars/{cal_id}/events"
        headers = {"Authorization": f"Bearer {access}"}
        base_params = {
            "timeMin": time_min,
            "timeMax": time_max,
            "singleEvents": "true",
            "orderBy": "startTime",
            "maxResults": "2500",
        }
        items: list = []
        page_token = None
        for _ in range(20):
            params = dict(base_params)
            if page_token:
                params["pageToken"] = page_token
            r = _client.get(url, headers=headers, params=params)
            if r.status_code != 200:
                logger.warning(f"GCal list_events HTTP {r.status_code}: {r.text[:200]}")
                break  # return whatever we've gathered so far (may be empty)
            payload = r.json()
            items.extend(payload.get("items", []))
            page_token = payload.get("nextPageToken")
            if not page_token:
                break
        out = []
        for it in items:
            color_id = str(it.get("colorId") or "")
            # The PM HQ week map also takes purple held days (color_ids).
            if color_id not in (color_ids or JOB_COLOR_IDS):
                continue  # skip non-job-colored events per spec
            event_id = it.get("id", "")
            # Worker filter — only events linked to their assigned
            # ScheduledJobs. Personal events (Alan's lunch, vendor
            # meetings) never reach a worker because they aren't in any
            # ScheduledJob.google_event_id. When worker_event_ids is None
            # (a see_all_jobs manager) there's no filtering — they see every
            # job-colored event, still sanitized below.
            if role == "worker" and worker_event_ids is not None:
                if event_id not in worker_event_ids:
                    continue
            start = it.get("start", {}) or {}
            end = it.get("end", {}) or {}
            # All-day events use {date}, timed use {dateTime}. Normalize.
            start_iso = start.get("dateTime") or start.get("date") or ""
            end_iso = end.get("dateTime") or end.get("date") or ""
            all_day = not start.get("dateTime")
            # Normalize any HTML in the description to clean text first, so
            # both admin (raw) and worker (sanitized) render it the same way.
            description = _html_to_text(it.get("description", "") or "")
            if role == "worker":
                from services.role_sanitizer import sanitize_for_worker
                description = sanitize_for_worker(description)
            out.append({
                "google_event_id": event_id,
                "summary": it.get("summary", "(no title)"),
                "description": description,
                "location": it.get("location", "") or "",
                "start": start_iso,
                "end": end_iso,
                "all_day": all_day,
                "html_link": it.get("htmlLink", ""),
                "status": it.get("status", "confirmed"),
                "color_id": color_id,
                "service_type": SERVICE_TYPE_BY_COLOR.get(color_id, "fence_staining"),
            })
        return out
    except Exception as e:
        logger.warning(f"GCal list_events failed: {e}")
        return []


# ─── Diagnostic helpers (admin-only callers) ────────────────────────────
# These return raw Google API data so we can debug why events aren't
# surfacing in the dashboard. Not used by the live Calendar page —
# scheduling.py exposes them under /api/google/*-debug endpoints.

def list_calendars_debug(db: Session) -> dict:
    """Return every Google calendar visible to Alan's connected account
    plus the calendar we're currently configured to query. Helps identify
    the case where Alan books jobs in a non-primary calendar (e.g. a
    dedicated "Fence Jobs" calendar) that our integration is ignoring."""
    try:
        access = _get_access_token(db)
    except Exception as e:
        return {"error": f"token unavailable: {e}", "configured_calendar_id": None, "calendars": []}

    configured = _calendar_id(db)
    try:
        r = _client.get(
            f"{CALENDAR_BASE}/users/me/calendarList",
            headers={"Authorization": f"Bearer {access}"},
            params={"maxResults": "250", "minAccessRole": "reader"},
        )
        if r.status_code != 200:
            return {
                "error": f"HTTP {r.status_code}: {r.text[:300]}",
                "configured_calendar_id": configured,
                "calendars": [],
            }
        items = r.json().get("items", [])
        # Strip down to the fields that actually matter for the diagnosis.
        calendars = [
            {
                "id": it.get("id", ""),
                "summary": it.get("summary", ""),
                "description": (it.get("description") or "")[:200],
                "primary": bool(it.get("primary")),
                "background_color": it.get("backgroundColor", ""),
                "foreground_color": it.get("foregroundColor", ""),
                "color_id": it.get("colorId", ""),
                "access_role": it.get("accessRole", ""),
                "selected": bool(it.get("selected")),
                "is_currently_syncing": it.get("id", "") == configured
                    or (it.get("primary") and configured == "primary"),
            }
            for it in items
        ]
        return {
            "configured_calendar_id": configured,
            "calendar_count": len(calendars),
            "calendars": calendars,
        }
    except Exception as e:
        return {
            "error": f"exception: {e}",
            "configured_calendar_id": configured,
            "calendars": [],
        }


def list_events_debug(db: Session, *, time_min: str, time_max: str, calendar_id: str | None = None) -> dict:
    """Return the raw Google API response for events in the given window,
    UNFILTERED. Lets us see exactly what colorId values (if any) come
    back, whether events are returned at all, and whether they look like
    they should be passing the live filter.

    `calendar_id` overrides the configured one for ad-hoc probing of a
    different calendar without touching the OAuth token row."""
    try:
        access = _get_access_token(db)
    except Exception as e:
        return {"error": f"token unavailable: {e}", "items": []}

    cal_id = calendar_id or _calendar_id(db)
    try:
        # Paginate so the diagnostic reflects the TRUE total (matches the live
        # list_events fix) rather than capping the count at one page.
        url = f"{CALENDAR_BASE}/calendars/{cal_id}/events"
        headers = {"Authorization": f"Bearer {access}"}
        base_params = {
            "timeMin": time_min,
            "timeMax": time_max,
            "singleEvents": "true",
            "orderBy": "startTime",
            "maxResults": "2500",
        }
        items: list = []
        page_token = None
        for _ in range(20):
            params = dict(base_params)
            if page_token:
                params["pageToken"] = page_token
            r = _client.get(url, headers=headers, params=params)
            if r.status_code != 200:
                if not items:
                    return {"error": f"HTTP {r.status_code}: {r.text[:500]}", "queried_calendar_id": cal_id, "items": []}
                break
            payload = r.json()
            items.extend(payload.get("items", []) or [])
            page_token = payload.get("nextPageToken")
            if not page_token:
                break

        # Color-distribution histogram is the key diagnostic — tells us
        # whether events have colorId set (good — filter logic is the
        # problem) or not (bad — calendar-level color inheritance, the
        # filter never sees the color).
        color_histogram: dict[str, int] = {}
        for it in items:
            cid = str(it.get("colorId") or "(none)")
            color_histogram[cid] = color_histogram.get(cid, 0) + 1

        # Slim each item to the fields that matter for diagnosis. Strip
        # the full payload because Google's responses are noisy (description
        # HTML, attendee lists, etc.) and we just need the signal.
        slim_items = [
            {
                "id": it.get("id", ""),
                "summary": it.get("summary", "(no title)"),
                "color_id": str(it.get("colorId") or "") or None,
                "start": (it.get("start") or {}).get("dateTime") or (it.get("start") or {}).get("date") or "",
                "end": (it.get("end") or {}).get("dateTime") or (it.get("end") or {}).get("date") or "",
                "creator": (it.get("creator") or {}).get("email", ""),
                "organizer": (it.get("organizer") or {}).get("email", ""),
                "status": it.get("status", ""),
                "passes_current_filter": str(it.get("colorId") or "") in JOB_COLOR_IDS,
            }
            for it in items
        ]
        return {
            "queried_calendar_id": cal_id,
            "total_events_in_window": len(items),
            "passing_current_filter": sum(1 for s in slim_items if s["passes_current_filter"]),
            "filter_rule": f"colorId must be in {sorted(JOB_COLOR_IDS)}",
            "color_histogram": color_histogram,
            "items": slim_items,
        }
    except Exception as e:
        return {"error": f"exception: {e}", "queried_calendar_id": cal_id, "items": []}
