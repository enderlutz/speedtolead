"""The thank-you text ten minutes after a customer pays online (Alan,
2026-12-15: "once they pay i want it to basically send them an automated
message with their receipt and thank them for the payment 5 minutes later",
then "maybe 10 ... it might remind them ... but we don't want to be pushy").
The receipt is the reason for the text and comes first; the review is one
soft line after it.

  * "Ask for a Google review" ticked on the invoice: thank you + receipt +
    the page with their fence's after photos and the Google button.
  * Not ticked (or they already left one or tapped the Google button, or the job isn't done yet): thank
    you + receipt.

Once per payment, ever. Not for the $250 deposit (that's a booking, with its
own messages), not for payments the office marks by hand (check, cash: those
can be days old, and "Text receipt" is right there), and not when somebody
already texted them that receipt. Reads the paid links each minute instead of
setting a timer, so a server restart can't lose one.

Behind `paid_thanks_text_on` (services/sales_flags.py), off by default."""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

KIND = "paid_thanks"
WAIT = timedelta(minutes=10)
TOO_LATE = timedelta(hours=1)        # a long outage: no text beats a strange late one
JOB_DONE = ("balance", "extra")      # paid when the work is finished
KINDS = (*JOB_DONE, "full")          # "full" is paid up front: no photos, no review yet
MAX_TRIES = 3


def _iso(d: datetime) -> str:
    return d.astimezone(timezone.utc).isoformat()


def _parse(s) -> datetime | None:
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except Exception:  # noqa: BLE001
        return None


def asks_review(db, link, lead) -> bool:
    """The box on the invoice, unless they already left a review, tapped the
    Google button after paying, or were asked for another bill today."""
    from database import SalesOutbox
    from services import google_review
    if link.kind not in JOB_DONE or link.ask_review in (0, -1):
        return False
    if google_review.state(lead)["status"] == "posted" or google_review.clicked([link]):
        return False
    since = _iso(datetime.now(timezone.utc) - timedelta(days=1))
    return (db.query(SalesOutbox.id)
            .filter(SalesOutbox.kind == KIND, SalesOutbox.lead_id == lead.id, SalesOutbox.status == "sent",
                    SalesOutbox.payload == "review", SalesOutbox.sent_at >= since).first()) is None


def words(lead, token: str, review: bool, photos: bool) -> str:
    from services import after_pay_hooks as hooks
    from services import greeting
    hi = greeting.greet(lead)
    if not review:
        return (f"{hi}, thank you for your payment and for choosing us! "
                f"Here's your receipt, you can save it to your phone: {hooks.receipt_url(token)}")
    what = "Your fence photos and our Google review link are here." if photos else "Our Google review link is here."
    return (f"{hi}, thank you for your payment! Here's your receipt: {hooks.receipt_url(token)}\n\n"
            f"{what} A review means a lot to the crew: {hooks.after_url(token)}")


def _already_texted(db, link) -> bool:
    """Alan or Amy sent this receipt by hand in the meantime."""
    from database import Message
    return (db.query(Message.id)
            .filter(Message.lead_id == link.lead_id, Message.direction == "outbound",
                    Message.body.contains(link.token),
                    Message.body.contains("/receipt/") | Message.body.contains("/after/")).first()) is not None


def send_due(db, *, now: datetime | None = None) -> int:
    """Every minute. Returns how many went out."""
    from database import CustomerPayment, Lead, PayLink, SalesOutbox
    from services import sales_flags
    if not sales_flags.is_on(db, sales_flags.PAID_THANKS_TEXT):
        return 0
    now = now or datetime.now(timezone.utc)
    links = (db.query(PayLink)
             .join(CustomerPayment, CustomerPayment.pay_link_token == PayLink.token)
             .filter(PayLink.status == "paid", PayLink.kind.in_(KINDS),
                     PayLink.paid_at >= _iso(now - TOO_LATE),
                     CustomerPayment.stripe_session_id.isnot(None)).distinct().all())
    sent = 0
    for link in links:
        paid = _parse(link.paid_at)
        if paid is None or now - paid < WAIT:
            continue
        try:
            sent += _one(db, link)
        except Exception as e:  # noqa: BLE001 - one customer never blocks the next
            db.rollback()
            logger.error("paid_thanks: %s failed: %s", link.lead_id, e)
    return sent


def _one(db, link) -> int:
    from database import Lead, SalesOutbox
    from services import after_pay_hooks as hooks
    from services import ghl
    from services.activity_log import log_event
    key = f"{KIND}:{link.token}"
    row = db.query(SalesOutbox).filter(SalesOutbox.idempotency_key == key).first()
    if row is not None and row.status != "pending":
        return 0
    lead = db.query(Lead).filter(Lead.id == link.lead_id).first()
    if row is None:
        stamp = _iso(datetime.now(timezone.utc))
        row = SalesOutbox(id=str(uuid.uuid4()), idempotency_key=key, kind=KIND, lead_id=link.lead_id, status="pending",
                          payload="", next_attempt_at=stamp, created_at=stamp, updated_at=stamp)
        db.add(row)
        db.commit()              # written down first: the key is unique, so it can't go out twice
    why = " ".join(hooks.send_blockers(lead)) or ("already texted by hand" if _already_texted(db, link) else "")
    if why:
        row.status, row.last_error = "cancelled", why[:240]
        db.commit()
        return 0
    review = asks_review(db, link, lead)
    photos = False
    if review:
        from services.company_cam import customer_photos
        photos = bool(customer_photos(db, link.lead_id))
    ok = bool(ghl.send_sms(lead.ghl_contact_id, words(lead, link.token, review, photos),
                           lead.ghl_location_id or None, idempotency_key=key))
    row.attempts = (row.attempts or 0) + 1
    row.updated_at = _iso(datetime.now(timezone.utc))
    if ok:
        row.status, row.sent_at, row.payload = "sent", row.updated_at, "review" if review else "receipt"
    elif row.attempts >= MAX_TRIES:
        row.status, row.last_error = "dead", str(ghl.last_send_error() or "send failed")[:240]
    db.commit()
    if ok:
        log_event(link.lead_id, "paid_thanks_sent", "Thank-you text sent: receipt" + (" + Google review" if review else ""))
    return int(ok)
