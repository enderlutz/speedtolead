"""Our own phones and laptops, remembered on the customer pages' web address
(Alan, 2026-12-15: he opened a customer's estimate and it said the customer opened it).

The dashboard and the customer pages are on two web addresses, and a login
cookie never crosses from one to the other, so on the estimate page Alan
looked like the customer. Once a month the dashboard steps through here: the
browser visits the customer address for an instant, we leave a "this is the
team" cookie there, and it goes straight back to the page it was on.

The cookie can't log anybody in: it is signed but already expired, and only
team_viewer() (api/proposals.py) reads it, to leave our opens out."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import RedirectResponse
from jose import JWTError, jwt

from api.auth import SECRET_ALGORITHM, get_current_user
from config import get_settings, proposal_base

router = APIRouter()
COOKIE = "at_team"
PURPOSE = "team-device"
MAX_AGE = 60 * 60 * 24 * 400       # the longest a browser allows; renewed monthly


def _ours(url: str) -> bool:
    """Only ever send the browser back to one of our own addresses."""
    from main import origins
    p = urlsplit(url or "")
    return p.scheme in ("https", "http") and f"{p.scheme}://{p.netloc}" in origins


@router.get("/team-device/link")
def team_device_link(back: str, user: dict = Depends(get_current_user)):
    """The address this browser should step through, good for 2 minutes."""
    if not _ours(back):
        raise HTTPException(status_code=400, detail="Unknown address")
    key = jwt.encode({"purpose": PURPOSE, "who": user.get("sub"), "name": user.get("name") or "",
                      "kind": user.get("role") or "", "back": back,
                      "exp": datetime.now(timezone.utc) + timedelta(minutes=2)},
                     get_settings().auth_secret, algorithm=SECRET_ALGORITHM)
    return {"url": f"{proposal_base()}/api/team-device?k={key}"}


@router.get("/team-device")
def team_device(k: str):
    try:
        c = jwt.decode(k, get_settings().auth_secret, algorithms=[SECRET_ALGORITHM])
    except JWTError:
        raise HTTPException(status_code=400, detail="This link has expired. Open the dashboard again.")
    if c.get("purpose") != PURPOSE or not _ours(c.get("back") or ""):
        raise HTTPException(status_code=400, detail="Not a team link")
    mark = jwt.encode({"sub": c["who"], "name": c.get("name") or "", "role": c.get("kind") or "team", "exp": 1},
                      get_settings().auth_secret, algorithm=SECRET_ALGORITHM)
    r = RedirectResponse(c["back"], status_code=302)
    r.set_cookie(COOKIE, mark, max_age=MAX_AGE, path="/", secure=True, httponly=True, samesite="lax")
    r.headers["Cache-Control"] = "no-store"
    return r
