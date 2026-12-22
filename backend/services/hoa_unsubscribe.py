"""First-party HOA unsubscribe (Phase 2B, 2026-12-21).

Link: {HOA_PUBLIC_BASE_URL}/api/public/hoa/u/{ref}.{sig}
  * ref = random opaque id (hoa_recipient_tokens), sig = HMAC-SHA256 of ref
    with HOA_UNSUBSCRIBE_SECRET (truncated). No email, name or row id in it.
  * GET shows a confirmation page only: link scanners never opt anyone out.
  * POST (the page's button, or an RFC 8058 one-click POST with body
    List-Unsubscribe=One-Click) suppresses globally, at once, idempotently;
    cancels every pending HOA step; prevents re-enrollment. No login, no fee,
    nothing else asked.
  * A broken, tampered or unknown link still gets a page with a plain
    "type your email to opt out" form, so nobody is ever stuck.
Opting out is never recorded as engagement (no reply, no "interest").
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

from hoa_models import HoaContact, HoaRecipientToken, HoaSuppression
from services.hoa_eligibility import audit, now_iso
from services.hoa_transport import env

PATH = "/api/public/hoa/u/"
ONE_CLICK_BODY = "List-Unsubscribe=One-Click"


def _secret() -> bytes:
    s = env("HOA_UNSUBSCRIBE_SECRET")
    return s.encode() if len(s) >= 32 else b""


def _sig(ref: str, key: bytes) -> str:
    mac = hmac.new(key, ref.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac[:18]).decode().rstrip("=")


def configured() -> bool:
    return bool(_secret()) and env("HOA_PUBLIC_BASE_URL").startswith("https://")


def link_for(db, contact: HoaContact, *, create: bool) -> str:
    """The contact's link, or '' when not configured (then nothing can send:
    the footer field stays unresolved). create=False never writes (preview)."""
    key = _secret()
    base = env("HOA_PUBLIC_BASE_URL").rstrip("/")
    if not key or not base.startswith("https://"):
        return ""
    row = db.query(HoaRecipientToken).filter(HoaRecipientToken.contact_id == contact.id).first()
    if row is None:
        if not create:
            return f"{base}{PATH}(made-at-send)"
        row = HoaRecipientToken(ref=secrets.token_urlsafe(16), contact_id=contact.id, created_at=now_iso())
        db.add(row)
        db.flush()
    return f"{base}{PATH}{row.ref}.{_sig(row.ref, key)}"


def resolve(db, token: str) -> HoaContact | None:
    """Contact for a valid token, else None (tampered/unknown/unconfigured)."""
    key = _secret()
    if not key or not token or "." not in token or len(token) > 200:
        return None
    ref, sig = token.rsplit(".", 1)
    if not hmac.compare_digest(_sig(ref, key), sig):
        return None
    row = db.get(HoaRecipientToken, ref)
    return db.get(HoaContact, row.contact_id) if row is not None else None


def opt_out(db, *, contact: HoaContact | None = None, email: str = "", via: str) -> dict:
    """Idempotent global suppression + stop everything pending."""
    from services.hoa_guard import lock_contact
    from services.hoa_outreach import _stop
    from hoa_models import HoaEnrollment
    if contact is not None:
        contact = lock_contact(db, contact.id) or contact
        e_norm = contact.email_norm or ""
    else:
        e_norm = (email or "").strip().lower()
        contact = db.query(HoaContact).filter(HoaContact.email_norm == e_norm).first() if e_norm else None
        if contact is not None:
            contact = lock_contact(db, contact.id) or contact
    already = bool(e_norm) and db.get(HoaSuppression, e_norm) is not None
    if e_norm and not already:
        db.add(HoaSuppression(email_norm=e_norm, reason="opt_out", source=via, created_at=now_iso()))
    stopped = 0
    if contact is not None:
        contact.suppressed, contact.suppressed_reason, contact.send_approved = 1, "opt_out", 0
        contact.eligibility, contact.hold_reason = "excluded", "suppressed"
        for en in db.query(HoaEnrollment).filter(HoaEnrollment.contact_id == contact.id,
                                                 HoaEnrollment.status.in_(("active", "paused"))):
            _stop(db, en, "opt_out")
            stopped += 1
        tok = db.query(HoaRecipientToken).filter(HoaRecipientToken.contact_id == contact.id).first()
        if tok is not None and not tok.used_at:
            tok.used_at = now_iso()
    audit(db, "recipient", "opt_out", contact.id if contact else "", via=via, already=already, stopped=stopped)
    db.commit()
    return {"ok": True, "already": already, "stopped": stopped}


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Sterling Fence Staining</title>
<style>body{{font:17px/1.5 system-ui,sans-serif;max-width:560px;margin:48px auto;padding:0 20px;color:#111}}
button{{font:inherit;padding:12px 20px;border-radius:8px;border:0;background:#111;color:#fff;min-height:44px}}
input{{font:inherit;padding:10px;width:100%;box-sizing:border-box;margin:8px 0;min-height:44px}}</style></head>
<body><h1 style="font-size:24px">Sterling Fence Staining</h1>{inner}</body></html>"""


def page_confirm(action: str) -> str:
    return PAGE.format(inner=f"""<p>Stop emails about HOA fence maintenance from Sterling Fence Staining?</p>
<form method="post" action="{action}"><button type="submit">Unsubscribe</button></form>""")


def page_done() -> str:
    return PAGE.format(inner="<p>You're unsubscribed. You won't get any more of these emails from us.</p>")


def page_fallback(action: str) -> str:
    return PAGE.format(inner=f"""<p>This link didn't work, but you can still unsubscribe. Type the email address
that got our message:</p><form method="post" action="{action}"><input type="email" name="email" required
autocomplete="email"><button type="submit">Unsubscribe</button></form>""")
