"""Follow-up #14: three-color inventory upgrade (owner decision 2026-12-05).

A Signature estimate gets Legacy (solid stain) at the Signature price because
Sterling has extra solid stain on the shelf. The text names the three colors
and carries one real photo of each, in the same order.

Everything here is a pure check: it reads what it is given and says either
"ok" with the values to send, or every reason it must NOT send. It sends
nothing, writes nothing, never picks another color, never shrinks the
message to two colors and never falls back to a text without the photos.

Reuses what exists:
  * prices      -> the estimate's own `tiers` (one estimate = one scope)
  * stock       -> stain_inventory (StainInventoryItem.gallons, last_counted_at)
  * photos      -> fence_photos (FencePhoto, filed under the stain's id)
  * promotion   -> the Promotion Manager's definition shape (promotions.py)

The definition below is PLANNED ONLY: nothing writes it to production, and
every color starts unverified. The owner fills in the photo picks, the
committed gallons and the profit rule, then approves it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional

COLOR_ORDER = ("pine_bark", "chocolate_chip", "october_brown")   # = order in the text = attachment order
GALLONS_PER_SQFT = Decimal(1) / Decimal(140)                       # both coats (owner rule, never doubled)
COUNT_MAX_AGE_DAYS = 14                                            # the 2-week shelf count
# MMS sizes: GHL/LeadConnector does not publish a hard limit we could verify.
# Kept conservative so three photos fit what US carriers commonly accept.
MAX_PHOTO_BYTES = 600_000
MAX_TOTAL_BYTES = 1_500_000

INVENTORY_UPGRADE_2026_12 = {
    "promo_id": "inventory-upgrade-2026-12",
    "version": 1,
    "kind": "inventory_upgrade",                 # never the monthly seasonal offer
    "name": "Extra solid stain: Signature -> Legacy at the Signature price",
    "rule": "legacy_at_signature_price",
    "stacks_with_other_promotions": False,      # owner approval needed to combine
    "approved_by": "",                          # owner approves the whole definition
    "approved_at": "",
    # Owner 2026-12-05: the "extra solid stain" line is a sales reason, not a
    # shelf claim; don't gate #14 on the stain count. True = check the shelf.
    "verify_inventory": False,
    # Profit floor for a Legacy job sold at the Signature price. None = not
    # checked (owner hasn't set one).
    "profit_rule": None,
    "material_allowance_pct": 10,               # proposed spare stain on top of sqft/140
    "colors": {
        "pine_bark": {"label": "Pine Bark", "manufacturer": "Valspar", "product": "", "finish": "solid",
                      "stain_id": "35fd7c95-2407-4bb8-ab12-c530ce523f02", "committed_gal": None,
                      "photo": {
                          "source": "company_cam_photos stain_after ce84dda3 (Stequita Jackson's job, crew after-photo)",
                          "lead_id": "140fe3b8-06d2-4642-ae46-354c7305404f", "version": "2026-12-05.v1", "url": "https://estimate.sterlingfencetx.com/followups/sterling_color_pine_bark_2026-12-05.jpg", "bytes": 174947,
                          "color_verified": "job recorded as Pine Bark solid (Valspar)",
                          "permission": "", "approved": ""}},
        "chocolate_chip": {"label": "Chocolate Chip", "manufacturer": "Valspar", "product": "", "finish": "solid",
                           "stain_id": "ad73d243-da98-4448-8158-646f436f0070", "committed_gal": None,
                           "photo": {
                          "source": "company_cam_photos stain_after 848ea7c4 (Oscar Chavez's job, crew after-photo)",
                          "lead_id": "c14d22b6-04aa-486d-bfc2-7652c9775551", "version": "2026-12-05.v1", "url": "https://estimate.sterlingfencetx.com/followups/sterling_color_chocolate_chip_2026-12-05.jpg", "bytes": 337950,
                          "color_verified": "job recorded as Chocolate Chip solid (Valspar)",
                          "permission": "", "approved": ""}},
        "october_brown": {"label": "October Brown", "manufacturer": "Valspar", "product": "", "finish": "solid",
                          "stain_id": "bb52bae5-9222-42b1-bd6a-2aa01cf4e22a", "committed_gal": None,
                          "photo": {
                          "source": "company_cam_photos stain_after 86b1e3b8 (Majdi Radaideh's job, crew after-photo)",
                          "lead_id": "dfbb07b4-f485-4625-8fcb-08cae3b0df96", "version": "2026-12-05.v1", "url": "https://estimate.sterlingfencetx.com/followups/sterling_color_october_brown_2026-12-05.jpg", "bytes": 319350,
                          "color_verified": "job recorded as October Brown solid (Valspar)",
                          "permission": "", "approved": ""}},
    },
    "history": [{"at": "2026-12-05", "by": "owner brief", "what": "three-color MMS replaces the SMS-only #14"}],
}
# A color's "photo", once the owner picks one:
#   {"fence_photo_id", "url" (https, MMS-size copy), "version", "bytes", "lead_id",
#    "color_verified": "who/when confirmed this fence is that solid color",
#    "permission": "who/when confirmed the homeowner is OK", "approved": "owner/when"}


def to_cents(v) -> Optional[int]:
    try:
        d = Decimal(str(v))
    except Exception:
        return None
    if not d.is_finite():
        return None
    return int((d * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def fmt_usd(cents: int) -> str:
    """600 -> "600", 413.46 -> "413.46" (the text supplies the "$")."""
    whole, rest = divmod(int(cents), 100)
    return f"{whole:,}" if rest == 0 else f"{whole:,}.{rest:02d}"


@dataclass
class Pricing:
    signature_cents: int = 0
    legacy_cents: int = 0
    savings_cents: int = 0
    blocked: list[str] = field(default_factory=list)


def pricing(estimate: dict) -> Pricing:
    """Savings from ONE estimate's own two package prices (same fence, same
    sides, same tax treatment by construction). `estimate` is Estimate.to_dict()."""
    p = Pricing()
    tiers = (estimate or {}).get("tiers") or {}
    sig, leg = to_cents(tiers.get("signature")), to_cents(tiers.get("legacy"))
    if not sig or sig <= 0:
        p.blocked.append("no Signature price on the estimate")
    if not leg or leg <= 0:
        p.blocked.append("no Legacy price on the estimate")
    if p.blocked:
        return p
    p.signature_cents, p.legacy_cents = sig, leg
    if leg <= sig:
        p.blocked.append("Legacy is not priced above Signature: no real savings")
        return p
    p.savings_cents = leg - sig
    if (estimate or {}).get("correction_pending"):
        p.blocked.append("estimate has a correction pending: re-check prices first")
    st = ((estimate or {}).get("status") or "").lower()
    if st in ("superseded", "void", "cancelled", "canceled", "lost"):
        p.blocked.append(f"estimate is {st}")
    closed = ((estimate or {}).get("closed_tier") or "").lower()
    if closed:
        p.blocked.append(f"already closed ({closed})")
    return p


def gallons_needed(sqft: float, allowance_pct: float = 0) -> float:
    if not sqft or sqft <= 0:
        return 0.0
    g = Decimal(str(sqft)) * GALLONS_PER_SQFT * (1 + Decimal(str(allowance_pct)) / 100)
    return float(g.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def _days_since(iso: str, now: datetime) -> Optional[float]:
    if not iso:
        return None
    try:
        d = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except Exception:
        return None
    d = d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    return (now - d).total_seconds() / 86400


@dataclass
class Result:
    ok: bool
    blocked: list[str]
    values: dict                  # {"upgrade_savings": "600"} when priced
    attachments: list[str]        # photo urls in COLOR_ORDER (only when ok)
    record: dict                  # what a send would snapshot


def check(promo: dict, *, estimate: dict, sqft: float, stock: dict, now: Optional[datetime] = None,
          prior_offers: Optional[list] = None, other_promotion_on_estimate: bool = False) -> Result:
    """Can #14 go out for this project right now?

    stock: stain_id -> {"gallons", "finish_type", "active", "last_counted_at"}
    prior_offers: earlier #14 sends for this project (any version).
    Every failed rule is listed; one failure blocks the whole message."""
    now = now or datetime.now(timezone.utc)
    blocked: list[str] = []

    if not (promo.get("approved_at") or "").strip():
        blocked.append("promotion not approved by the owner")
    if prior_offers:
        blocked.append("this upgrade was already offered on this project")
    if other_promotion_on_estimate and not promo.get("stacks_with_other_promotions"):
        blocked.append("another promotion is already on this estimate (no stacking without owner approval)")

    pr = pricing(estimate)
    blocked += pr.blocked

    need = gallons_needed(sqft, promo.get("material_allowance_pct") or 0)
    if need <= 0:
        blocked.append("no fence square footage on the estimate: can't check stain")

    colors = promo.get("colors") or {}
    attachments: list[str] = []
    total_bytes = 0
    per_color: dict = {}
    for cid in COLOR_ORDER:
        c = colors.get(cid)
        if not c:
            blocked.append(f"{cid}: color missing from the promotion")
            continue
        name = c.get("label") or cid
        if (c.get("finish") or "") != "solid":
            blocked.append(f"{name}: not a solid stain")
        s = stock.get(c.get("stain_id") or "")
        on_hand = committed = None
        if not promo.get("verify_inventory", True):
            pass
        elif s is None or not s.get("active", True):
            blocked.append(f"{name}: not in the stain inventory")
        elif (s.get("finish_type") or "") != "solid":
            blocked.append(f"{name}: inventory row is not the solid finish")
        else:
            on_hand = float(s.get("gallons") or 0)
            age = _days_since(s.get("last_counted_at") or "", now)
            if age is None or age > COUNT_MAX_AGE_DAYS:
                blocked.append(f"{name}: shelf count not verified in the last {COUNT_MAX_AGE_DAYS} days")
            if c.get("committed_gal") is None:
                blocked.append(f"{name}: gallons already promised to booked jobs not entered")
            else:
                committed = float(c["committed_gal"])
                if need > 0 and on_hand - committed < need:
                    blocked.append(f"{name}: not enough stain ({on_hand - committed:g} gal free, "
                                   f"needs ~{need:g})")
        ph = c.get("photo") or {}
        if not ph:
            blocked.append(f"{name}: no approved photo")
        else:
            for k, why in (("color_verified", "photo not confirmed as this solid color"),
                           ("permission", "homeowner OK for the photo not recorded"),
                           ("approved", "photo not approved by the owner")):
                if not (ph.get(k) or "").strip():
                    blocked.append(f"{name}: {why}")
            url = (ph.get("url") or "").strip()
            if not url.startswith("https://") or " " in url:
                blocked.append(f"{name}: photo link is not a secure https link")
            b = int(ph.get("bytes") or 0)
            if b <= 0 or b > MAX_PHOTO_BYTES:
                blocked.append(f"{name}: photo is not MMS size (needs a copy under {MAX_PHOTO_BYTES // 1000} KB)")
            total_bytes += max(b, 0)
            attachments.append(url)
        per_color[cid] = {"on_hand_gal": on_hand, "committed_gal": committed,
                          "photo_id": ph.get("fence_photo_id", ""), "photo_version": ph.get("version", "")}
    if total_bytes > MAX_TOTAL_BYTES:
        blocked.append(f"three photos together are over {MAX_TOTAL_BYTES // 1000} KB")

    values = {"upgrade_savings": fmt_usd(pr.savings_cents)} if pr.savings_cents > 0 else {}
    record = {"promo_id": promo.get("promo_id"), "promo_version": promo.get("version"),
              "signature_cents": pr.signature_cents, "legacy_cents": pr.legacy_cents,
              "savings_cents": pr.savings_cents, "gallons_needed": need, "colors": per_color,
              "attachment_order": list(COLOR_ORDER), "estimate_id": (estimate or {}).get("id", "")}
    ok = not blocked
    return Result(ok, blocked, values, attachments if ok else [], record)
