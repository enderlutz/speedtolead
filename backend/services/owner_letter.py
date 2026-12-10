"""Follow-up #4 (and #11 phase 1, without the portrait), the owner's personal letter, as an email (handoff 2026-12-05
§5 #4): HTML with the approved portrait above the signature, a plain-text
part, a footer with the postal address and a way to unsubscribe.

No link, no button, no promotion. Sender name / Reply-To are not set here
(the existing LC Email route and GHL conversation routing are kept;
per-message display name is still being verified in GHL).

Needs, before it can go out (blocked otherwise):
  * the portrait: frontend/public/team/sterling_owner_email_portrait.jpg on the
    public site (system_config `owner_portrait_url` overrides)
  * system_config `business_postal_address`  the address shown in the footer
"""
from __future__ import annotations

import html as _html
from dataclasses import dataclass

PORTRAIT_ALT = "Alan, owner of Sterling Fence Staining"
# The owner-approved portrait (Alan, 2026-12-05), resized to 652x800 / ~110 KB
# for email and MMS, nothing else changed. Served by the public site.
PORTRAIT_PATH = "/team/sterling_owner_email_portrait.jpg"
PORTRAIT_ASSET = {"key": "owner_portrait", "file": "sterling_owner_email_portrait.jpg", "version": "2026-12-05.v1"}


def portrait_url(db=None) -> str:
    """system_config `owner_portrait_url` if set, else the public site's copy.
    "" when neither is an https address (local dev)."""
    url = ""
    if db is not None:
        try:
            from database import SystemConfig
            url = (SystemConfig.get(db, "owner_portrait_url", "") or "").strip()
        except Exception:  # noqa: BLE001
            url = ""
    if not url:
        try:
            from config import get_settings
            url = (get_settings().frontend_url or "").rstrip("/") + PORTRAIT_PATH
        except Exception:  # noqa: BLE001
            url = ""
    return url if url.startswith("https://") else ""


UNSUBSCRIBE_LINE = "If you'd rather not get these emails, reply UNSUBSCRIBE and we will stop."


@dataclass
class Letter:
    subject: str
    html: str
    text: str
    blocked: str = ""


def build(rendered_body: str, subject: str, *, portrait_url: str, postal_address: str,
          with_portrait: bool = True) -> Letter:
    """`rendered_body` is #4's approved text after [first_name] is filled,
    with the "[owner_portrait]" line already removed; the portrait goes
    right before the signature ("Alan")."""
    if with_portrait and not (portrait_url or "").startswith("https://"):
        return Letter(subject, "", "", blocked="owner_portrait_url not set")
    if not (postal_address or "").strip():
        return Letter(subject, "", "", blocked="business_postal_address not set")
    paras = [p.strip() for p in rendered_body.strip().split("\n\n") if p.strip()]
    sig_at = next((i for i, p in enumerate(paras) if p.startswith("Alan")), len(paras))
    body_paras, sig = paras[:sig_at], paras[sig_at:]

    def p(t: str) -> str:
        return f'<p style="margin:0 0 16px;font-size:16px;line-height:1.5;color:#1c1917">{_html.escape(t).replace(chr(10), "<br>")}</p>'

    img = (f'<p style="margin:8px 0 16px"><img src="{_html.escape(portrait_url)}" alt="{_html.escape(PORTRAIT_ALT)}" '
           f'width="160" style="display:block;width:160px;max-width:100%;height:auto;border-radius:8px"></p>')
    footer = (f'<p style="margin:32px 0 0;font-size:12px;line-height:1.5;color:#78716c">'
              f'Sterling Fence Staining &middot; {_html.escape(postal_address)}<br>{_html.escape(UNSUBSCRIBE_LINE)}</p>')
    if not with_portrait:
        img = ""                                     # #11 phase 1: plain personal email
    html_doc = ('<div style="font-family:Arial,Helvetica,sans-serif;max-width:560px">'
                + "".join(p(x) for x in body_paras) + img + "".join(p(x) for x in sig) + footer + "</div>")
    text = "\n\n".join(body_paras + sig) + f"\n\n--\nSterling Fence Staining, {postal_address}\n{UNSUBSCRIBE_LINE}"
    return Letter(subject, html_doc, text)


# ── Follow-up #11 video version (owner brief 2026-12-08) ─────────────────
# Same letter shape as above. The line holding the video link (the wording's
# "[owner_video_url]", already filled with this send's tracked link) becomes a clickable
# picture (a real frame of the V3 video with a play button, never the logo
# or a stock photo) plus a plain text link to the same page for email apps
# that block pictures. No attachment, no embedded/autoplay video, no offer,
# no estimate or booking link.
VIDEO_THUMB_PATH = "/owner-message/email-thumbnail.jpg"
VIDEO_THUMB_ALT = "Play a quick video message from Alan"
VIDEO_LINK_TEXT = "Watch my quick video message."   # Alan, 2026-12-10


def video_thumbnail_url() -> str:
    try:
        from config import get_settings
        url = (get_settings().frontend_url or "").rstrip("/") + VIDEO_THUMB_PATH
    except Exception:  # noqa: BLE001
        url = ""
    return url if url.startswith("https://") else ""


def build_video(rendered_body: str, subject: str, *, video_url: str, thumbnail_url: str,
                postal_address: str) -> Letter:
    """`rendered_body` is #11's video wording after [first_name] is filled.
    `video_url` is the verified, tracked /owner-message link for this send."""
    if not (video_url or "").startswith("https://") or " " in video_url:
        return Letter(subject, "", "", blocked="owner video link not verified")
    if not (thumbnail_url or "").startswith("https://"):
        return Letter(subject, "", "", blocked="video thumbnail not hosted")
    if not (postal_address or "").strip():
        return Letter(subject, "", "", blocked="business_postal_address not set")
    paras = [p.strip() for p in rendered_body.strip().split("\n\n") if p.strip()]

    def p(t: str) -> str:
        return f'<p style="margin:0 0 16px;font-size:16px;line-height:1.5;color:#1c1917">{_html.escape(t).replace(chr(10), "<br>")}</p>'

    href = _html.escape(video_url)
    video_html = (f'<p style="margin:8px 0 6px"><a href="{href}" style="text-decoration:none">'
                  f'<img src="{_html.escape(thumbnail_url)}" alt="{_html.escape(VIDEO_THUMB_ALT)}" width="300" '
                  f'style="display:block;width:300px;max-width:100%;height:auto;border:0;border-radius:12px"></a></p>'
                  f'<p style="margin:0 0 16px;font-size:15px;line-height:1.5">'
                  f'<a href="{href}" style="color:#1c1917;text-decoration:underline">{_html.escape(VIDEO_LINK_TEXT)}</a></p>')
    footer = (f'<p style="margin:32px 0 0;font-size:12px;line-height:1.5;color:#78716c">'
              f'Sterling Fence Staining &middot; {_html.escape(postal_address)}<br>{_html.escape(UNSUBSCRIBE_LINE)}</p>')
    html_parts, text_parts = [], []
    for x in paras:
        if x == video_url.strip():
            html_parts.append(video_html)
            text_parts.append(video_url)            # plain-text version: the link on its own line
        else:
            html_parts.append(p(x))
            text_parts.append(x)
    if video_html not in html_parts:
        return Letter(subject, "", "", blocked="video wording has no video spot")
    html_doc = '<div style="font-family:Arial,Helvetica,sans-serif;max-width:560px">' + "".join(html_parts) + footer + "</div>"
    text = "\n\n".join(text_parts) + f"\n\n--\nSterling Fence Staining, {postal_address}\n{UNSUBSCRIBE_LINE}"
    return Letter(subject, html_doc, text)
