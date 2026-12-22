"""Public HOA endpoints (Phase 2B, 2026-12-21). No login, by design:

  GET  /api/public/hoa/u/{token}     confirmation page only (scanner-safe)
  POST /api/public/hoa/u/{token}     opt out (page button or RFC 8058 one-click)
  POST /api/public/hoa/unsubscribe   fallback form: opt out by typing the email
  POST /api/public/hoa/provider-events/{provider}   signed provider webhook

Nothing here shows who a token belongs to, and the webhook is checked on its
raw body before anything is parsed. Residential webhooks are elsewhere.
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse

from database import get_db
from services import hoa_unsubscribe as unsub

router = APIRouter()
_HDRS = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex", "Referrer-Policy": "no-referrer"}


@router.get("/public/hoa/u/{token}", response_class=HTMLResponse)
def unsubscribe_page(token: str):
    db = get_db()
    try:
        c = unsub.resolve(db, token)       # read only: GET never changes anything
    finally:
        db.close()
    if c is None:
        return HTMLResponse(unsub.page_fallback("/api/public/hoa/unsubscribe"), headers=_HDRS)
    return HTMLResponse(unsub.page_confirm(f"/api/public/hoa/u/{token}"), headers=_HDRS)


@router.post("/public/hoa/u/{token}")
async def unsubscribe_post(token: str, request: Request):
    raw = (await request.body())[:2000]
    one_click = unsub.ONE_CLICK_BODY.encode() in raw
    db = get_db()
    try:
        c = unsub.resolve(db, token)
        if c is None:
            # RFC 8058: no redirect. A bad token still gets a way out.
            if one_click:
                return JSONResponse({"ok": False, "error": "unknown link"}, status_code=404, headers=_HDRS)
            return HTMLResponse(unsub.page_fallback("/api/public/hoa/unsubscribe"), status_code=404, headers=_HDRS)
        unsub.opt_out(db, contact=c, via="one_click" if one_click else "link")
    finally:
        db.close()
    if one_click:
        return JSONResponse({"ok": True}, headers=_HDRS)
    return HTMLResponse(unsub.page_done(), headers=_HDRS)


@router.post("/public/hoa/unsubscribe", response_class=HTMLResponse)
async def unsubscribe_by_email(request: Request):
    form = await request.form()
    email = str(form.get("email") or "").strip().lower()[:254]
    if "@" in email:
        db = get_db()
        try:
            unsub.opt_out(db, email=email, via="fallback_form")
        finally:
            db.close()
    # Same answer either way: never reveal whether an address was on file.
    return HTMLResponse(unsub.page_done(), headers=_HDRS)


@router.post("/public/hoa/provider-events/{provider}")
async def provider_events(provider: str, request: Request):
    from services import hoa_provider_events as pe
    from services.hoa_transport import env
    secret = env("HOA_WEBHOOK_SECRET")
    if provider != "bulko" or not secret:
        return JSONResponse({"ok": False}, status_code=404)
    raw = await request.body()
    db = get_db()
    try:
        out = pe.handle(db, raw, dict(request.headers), secret, provider=provider)
    except pe.BadSignature:
        return JSONResponse({"ok": False}, status_code=401)
    finally:
        db.close()
    return JSONResponse({"ok": True, "result": out.get("result", "")})
