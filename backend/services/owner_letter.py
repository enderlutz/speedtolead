"""Follow-up #4, the owner's personal letter, as an email (handoff 2026-12-05
§5 #4): HTML with the approved portrait above the signature, a plain-text
part, a footer with the postal address and a way to unsubscribe.

No link, no button, no promotion. Sender name / Reply-To are not set here
(the existing LC Email route and GHL conversation routing are kept;
per-message display name is still being verified in GHL).

Needs, before it can go out (blocked otherwise):
  * system_config `owner_portrait_url`   a public https URL we host (no customer data)
  * system_config `business_postal_address`  the address shown in the footer
"""
from __future__ import annotations

import html as _html
from dataclasses import dataclass

PORTRAIT_ALT = "Alan, owner of Sterling Fence Staining"
UNSUBSCRIBE_LINE = "If you'd rather not get these emails, reply UNSUBSCRIBE and we will stop."


@dataclass
class Letter:
    subject: str
    html: str
    text: str
    blocked: str = ""


def build(rendered_body: str, subject: str, *, portrait_url: str, postal_address: str) -> Letter:
    """`rendered_body` is #4's approved text after [first_name] is filled,
    with the "[owner_portrait]" line already removed; the portrait goes
    right before the signature ("Alan")."""
    if not (portrait_url or "").startswith("https://"):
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
    html_doc = ('<div style="font-family:Arial,Helvetica,sans-serif;max-width:560px">'
                + "".join(p(x) for x in body_paras) + img + "".join(p(x) for x in sig) + footer + "</div>")
    text = "\n\n".join(body_paras + sig) + f"\n\n--\nSterling Fence Staining, {postal_address}\n{UNSUBSCRIBE_LINE}"
    return Letter(subject, html_doc, text)
