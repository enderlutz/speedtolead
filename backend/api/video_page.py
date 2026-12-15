"""Follow-up #6 process video page (/difference, a static page on the public
site): records what a customer did with the video (2026-12-05).

The text link carries an anonymous code (?v=...). Only codes this system
made (video_links) are recorded, so nobody can fill the table with junk.
Link-preview robots never count, and a team member's phone is recorded as
the team, not the customer. Opening the page is not watching. The #6 video
starts by itself with the sound off (2026-12-15), so "play" and the
25/50/75/100% marks only say it ran; "sound" (they tapped for sound) is the
sign somebody is watching.
"""
from __future__ import annotations

import re
import secrets
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from api.auth import require_staff
from api.proposals import _is_bot_view, team_viewer
from database import VideoEvent, VideoLink, get_db

router = APIRouter()

PAGE_PATH = "/difference"
ASSET_VERSION = "sterling-vsl-v2"
# Follow-up #11 (Day 21): Alan's owner message, its own page and asset. The
# Day 3 video above is unchanged; both share the same event recording.
OWNER_PAGE_PATH = "/owner-message"
OWNER_ASSET_VERSION = "sterling-owner-message-v3"
PAGES = {6: (PAGE_PATH, ASSET_VERSION), 11: (OWNER_PAGE_PATH, OWNER_ASSET_VERSION)}
EVENTS = ("open", "play", "sound", "p25", "p50", "p75", "p100")
_CODE = re.compile(r"^[A-Za-z0-9_-]{8,40}$")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def make_link(db, base_url: str, *, lead_id: str, run_id: str = "", slot: int = 6) -> str:
    """A new anonymous code for this customer + send; returns the URL to put
    in the message. `base_url` is the verified page address (https only):
    /difference for #6, /owner-message for #11."""
    if not (base_url or "").startswith("https://") or slot not in PAGES:
        return ""
    code = secrets.token_urlsafe(9)                      # 12 chars
    db.add(VideoLink(code=code, lead_id=lead_id, run_id=run_id, slot=slot,
                     asset_version=PAGES[slot][1], created_at=_now()))
    db.flush()
    return f"{base_url.rstrip('/')}?v={code}"


class EventIn(BaseModel):
    v: str = ""
    e: str = ""
    ver: str = ""


@router.post("/public/video/event")
def video_event(body: EventIn, request: Request):
    if body.e not in EVENTS or not _CODE.match(body.v or ""):
        return {"ok": True}
    if _is_bot_view(request.headers.get("user-agent", "")):
        return {"ok": True}
    team = team_viewer(request)
    db = get_db()
    try:
        link = db.query(VideoLink).filter(VideoLink.code == body.v).first()
        if link is None:
            return {"ok": True}
        dup = (db.query(VideoEvent.id)
               .filter(VideoEvent.code == body.v, VideoEvent.event == body.e, VideoEvent.team == (team or ""))
               .first())
        if dup is None:
            db.add(VideoEvent(id=str(uuid.uuid4()), code=body.v, lead_id=link.lead_id or "",
                              event=body.e, asset_version=(body.ver or link.asset_version or "")[:40],
                              team=team or "", at=_now()))
            db.commit()
        return {"ok": True}
    finally:
        db.close()


def lead_video_summary(db, lead_id: str, asset_version: str = "") -> dict:
    """{event: first time} for the customer (team opens left out). Pass an
    asset_version to keep the #6 and #11 videos apart."""
    q = db.query(VideoEvent.event, VideoEvent.at).filter(VideoEvent.lead_id == lead_id, VideoEvent.team == "")
    if asset_version:
        q = q.filter(VideoEvent.asset_version == asset_version)
    rows = q.order_by(VideoEvent.at).all()
    out: dict = {}
    for ev, at in rows:
        out.setdefault(ev, at)
    return out


@router.get("/video/stats")
def video_stats(slot: int = 6, user: dict = Depends(require_staff)):
    """How many customers reached each step (customers only, robots and
    team left out). Opened is not watched. ?slot=11 for the owner message."""
    db = get_db()
    try:
        page, version = PAGES.get(slot, PAGES[6])
        links = db.query(VideoLink.code).filter(VideoLink.slot == slot).count()
        codes = db.query(VideoLink.code).filter(VideoLink.slot == slot)
        counts = {}
        for ev in EVENTS:
            counts[ev] = (db.query(VideoEvent.code)
                          .filter(VideoEvent.event == ev, VideoEvent.team == "", VideoEvent.code.in_(codes))
                          .distinct().count())
        return {"slot": slot, "page": page, "links_sent": links, "customers": counts, "asset_version": version}
    finally:
        db.close()
