"""
Fence staining pricing engine — ported from AT-System parent.
Zone-based pricing, 3-tier system (Essential/Signature/Legacy),
Green/Yellow/Red approval logic.
Pricing can be overridden via PricingConfig DB table.
"""
from __future__ import annotations
import json
import logging
from typing import Any

logger = logging.getLogger(__name__)

# --- Default zone zip code sets (overridden by DB if configured) ---

BASE_ZONE_ZIPS = {
    "77040", "77041", "77064", "77065", "77066", "77067", "77068",
    "77069", "77070", "77084", "77095", "77355", "77362", "77375", "77377",
    "77379", "77388", "77410", "77429", "77433", "77447", "77449", "77493",
}

BLUE_ZONE_ZIPS = {
    "77024", "77077", "77079", "77094", "77354", "77380", "77381",
    "77382", "77384", "77385", "77386", "77389", "77441", "77450", "77494",
    # Added 2026-10-19 (Alan): north Houston / 1960 / Spring Branch, Waller,
    # Brookshire, Alief. Leads came in from these with no zone at all.
    "77014", "77073", "77088", "77090", "77091", "77018", "77055", "77484", "77423", "77083",
    "77092",  # Oak Forest (2026-10-23)
}

PURPLE_ZONE_ZIPS = {
    "77479", "77478", "77406", "77407", "77469", "77471", "77043", "77042",
    "77057", "77008", "77007", "77302", "77303", "77304", "77316", "77459",
    "77477", "77489", "77498", "77301", "77305", "77306", "77318", "77356",
    "77009", "77003", "77004", "77006", "77019", "77027", "77056", "77025",
    "77030", "77074", "77036", "77063", "77096", "77044", "77396", "77345",
    "77346", "77338", "77339", "77373",
    # Added 2026-10-19 (Alan): Porter, Roman Forest, inner loop, Bellaire,
    # and the closer south/east Houston zips (~35 min).
    "77365", "77357", "77005", "77401", "77002",
    "77047", "77048", "77033", "77051", "77530",
    # Added 2026-10-23 (Alan): Upper Kirby, Kashmere, Sheldon, Hiram Clarke, Fresno.
    "77098", "77028", "77049", "77045", "77053",
}

# Far zone (Alan, 2026-10-19): 50–75+ min out, south and east. We still take
# them, at +20¢ a square foot for the drive.
FAR_ZONE_ZIPS = {
    "77535", "77515", "77523", "77539", "77573", "77583", "77521",
    "77578", "77581", "77584", "77536", "77532", "77545",
    # Added 2026-10-23 (Alan): Plantersville, Splendora, Cleveland, Wharton.
    "77363", "77372", "77327", "77488",
}

ZONE_SURCHARGES: dict[str, float | None] = {
    "Base": 0.00,
    "Blue": 0.08,     # 30–45 min drive (Alan, 2026-10-16; was 0.02)
    "Purple": 0.12,   # 45–75 min drive (Alan, 2026-10-16; was 0.05)
    "Far": 0.20,      # 50–75+ min, south and east (Alan, 2026-10-19)
    "Outside": None,
}

# --- Default pricing tiers per sqft by age bracket ---

TIER_RATES: dict[str, dict[str, float] | None] = {
    "brand_new": {"essential": 0.72, "signature": 0.84, "legacy": 1.09},
    "1_6yr":     {"essential": 0.74, "signature": 0.86, "legacy": 1.11},
    "6_15yr":    {"essential": 0.76, "signature": 0.88, "legacy": 1.13},
    "15plus":    None,
}

# --- Size surcharge (Alan, 2026-10-16: "Realistic Size Surcharges") ---
# Small fences carry the same setup, wash and drive as big ones, so they pay
# more per sq ft, stepping down as the fence grows. This replaced a flat
# +$0.25/sqft that only applied between 500 and 1,000 sq ft: under 500 got
# nothing, and 1,001 sq ft quoted LESS than 900 ("less for more").
#
# Each tier is "up to N sq ft adds R per sq ft"; over the last tier adds
# nothing. A tier boundary must never make a bigger fence cheaper, so when
# the rate steps down the dollar add-on eases off no faster than the base
# price grows (see size_surcharge_dollars).
SIZE_TIERS: list[dict] = [
    {"up_to": 400, "rate": 0.45},    # PDF: +$0.40–0.50
    {"up_to": 700, "rate": 0.28},    # PDF: +$0.25–0.30
    {"up_to": 1000, "rate": 0.25},   # same as the old band, so no size
                                     # quotes less than it used to (Alan)
    {"up_to": 1200, "rate": 0.12},   # PDF: +$0.10–0.15
]                                    # over 1,200: base rate
# The least a job can come to (Essential; the other packages keep their gap
# above it). PDF: $550–650.
MIN_JOB_PRICE = 600.0
MIN_SQFT_AUTO = 500

# Kept for anything still importing the old names; nothing prices with them.
SIZE_SURCHARGE_RATE = 0.0
SIZE_SURCHARGE_MIN = 0
SIZE_SURCHARGE_MAX = 0


def _load_pricing_config() -> dict | None:
    """Try to load pricing config from DB. Returns None if not configured."""
    try:
        from database import get_db, PricingConfig
        db = get_db()
        try:
            cfg = db.query(PricingConfig).filter(PricingConfig.service_type == "fence_staining").first()
            if cfg and cfg.config:
                data = json.loads(cfg.config) if isinstance(cfg.config, str) else cfg.config
                return data if data else None
            return None
        finally:
            db.close()
    except Exception:
        return None


def _get_zone_zips() -> tuple[set, set, set]:
    """Return (base, blue, purple) zip sets, from DB config or defaults."""
    cfg = _load_pricing_config()
    if cfg and "zones" in cfg:
        zones = cfg["zones"]
        return (
            set(zones.get("base", list(BASE_ZONE_ZIPS))),
            set(zones.get("blue", list(BLUE_ZONE_ZIPS))),
            set(zones.get("purple", list(PURPLE_ZONE_ZIPS))),
        )
    return BASE_ZONE_ZIPS, BLUE_ZONE_ZIPS, PURPLE_ZONE_ZIPS


def _get_far_zips() -> set:
    cfg = _load_pricing_config()
    if cfg and "zones" in cfg and "far" in cfg["zones"]:
        return set(cfg["zones"]["far"])
    return FAR_ZONE_ZIPS


def _get_tier_rates() -> dict[str, dict[str, float] | None]:
    """Return tier rates from DB config or defaults."""
    cfg = _load_pricing_config()
    if cfg and "tier_rates" in cfg:
        return cfg["tier_rates"]
    return TIER_RATES


def _get_size_config() -> tuple[list[dict], float]:
    """(size tiers, minimum job price) from the Pricing page, else defaults.
    The old flat-band "surcharge" setting is deliberately ignored."""
    cfg = _load_pricing_config() or {}
    tiers = SIZE_TIERS
    raw = cfg.get("size_tiers")
    if isinstance(raw, list) and raw:
        try:
            tiers = sorted(({"up_to": float(t["up_to"]), "rate": float(t["rate"])} for t in raw),
                           key=lambda t: t["up_to"])
        except (KeyError, TypeError, ValueError):
            tiers = SIZE_TIERS
    try:
        min_job = float(cfg.get("min_job_price", MIN_JOB_PRICE))
    except (TypeError, ValueError):
        min_job = MIN_JOB_PRICE
    return tiers, min_job


def size_surcharge_dollars(sqft: float, tiers: list[dict], taper_rate: float) -> float:
    """The small-job add-on in dollars for a fence of `sqft`.

    The tier's rate × sqft, except just past a tier boundary, where the
    add-on the smaller fence paid eases off at `taper_rate` per sq ft (the
    cheapest base rate). The base price grows at least that fast, so the
    total never drops as the fence gets bigger.
    """
    if sqft <= 0:
        return 0.0
    rate = next((t["rate"] for t in tiers if sqft < t["up_to"]), 0.0)
    best = sqft * rate
    for t in tiers:
        if sqft >= t["up_to"]:
            best = max(best, t["up_to"] * t["rate"] - taper_rate * (sqft - t["up_to"]))
    return round(max(best, 0.0), 2)


# --- Helpers ---

def get_zone(zip_code: str) -> str:
    base, blue, purple = _get_zone_zips()
    z = str(zip_code).strip()[:5]
    if z in base:
        return "Base"
    if z in blue:
        return "Blue"
    if z in purple:
        return "Purple"
    if z in _get_far_zips():
        return "Far"
    return "Outside"


def parse_fence_height(height_str: str) -> float:
    """The fence height in feet. 4, 5, 6, 6.5, 7, 8 and 10 ft (Alan,
    2026-12-19: short ranch and front fences come in at 4 ft, and a 4 ft
    answer used to be priced as 6 ft). Blank or unknown = 6 ft."""
    s = str(height_str).lower().strip()
    if "6.5" in s or "rot board" in s:
        return 6.5
    for num in ("10", "8", "7", "6", "5", "4"):
        if s.startswith(num):
            return float(num)
    return 6.0


def parse_age_bracket(age_str: str) -> str:
    s = str(age_str).lower().strip()
    if "brand new" in s or "less than 6" in s:
        return "brand_new"
    if "1-6" in s or "1\u20136" in s:
        return "1_6yr"
    if "6-15" in s or "6\u201315" in s:
        return "6_15yr"
    if "15" in s or "older" in s:
        return "15plus"
    # Blank or "I don't know" (Alan, 2026-10-18): price 1–6 years. A customer
    # with a really old fence knows it. This used to fall through to 15+,
    # which left those leads with no price at all.
    return "1_6yr"


def parse_priority(timeline_str: str) -> str:
    s = str(timeline_str).lower().strip()
    if "as soon" in s or "possible" in s:
        return "HOT"
    if "2 weeks" in s or "two weeks" in s:
        return "HIGH"
    if "this month" in s or "sometime" in s:
        return "MEDIUM"
    return "LOW"


def get_approval_status(
    age_bracket: str,
    zone: str,
    sqft: float,
    has_addons: bool,
    confident: bool = True,
) -> tuple[str, str]:
    red_reasons = []
    if not confident:
        red_reasons.append("VA not confident in measurement")
    if zone == "Outside":
        red_reasons.append("Outside service zone")
    if 0 < sqft < MIN_SQFT_AUTO:
        red_reasons.append(f"Job too small ({sqft:.0f} sqft)")
    if red_reasons:
        return "red", "; ".join(red_reasons)
    # Older than 15 years (Alan, 2026-10-19): we still do it, priced as 6–15
    # years. It usually needs repairs, which is where the money is.
    if age_bracket == "15plus":
        return "yellow", "Fence 15+ years old: priced as 6-15 years, walk the repairs"
    if has_addons:
        return "yellow", "Add-on services requested"
    return "green", "All criteria met"


def determine_kanban_column(form_data: dict, approval_status: str, zip_code: str, approval_reason: str = "") -> str:
    """Auto-assign kanban column based on data completeness + approval."""
    address = str(form_data.get("address") or "").strip()
    has_zip = bool(zip_code and len(str(zip_code).strip()) >= 5)

    if not address and not has_zip:
        return "no_address"

    linear_feet = float(form_data.get("linear_feet") or 0)
    if linear_feet == 0:
        return "needs_info"

    if approval_status == "red":
        # Route to not_confident for specific reasons, needs_review for others
        reason_lower = approval_reason.lower()
        if "not confident" in reason_lower or "outside service zone" in reason_lower or "too small" in reason_lower:
            return "not_confident"
        return "needs_review"
    # Yellow (add-ons) goes to hot_lead — add-on shown as icon on card instead of separate column
    return "hot_lead"


# --- Main calculator ---

# A price just over a thousand mark reads like the next thousand on the call
# ("three thousand three dollars"). Alan, 2026-11-09: a price just over a
# thousand drops just under it ($3,003.31 -> about $2,996.54),
# but never by more than the cap for that thousand, so a small job doesn't
# lose 5%. Only the automatic price; a price typed by hand is left alone.
UNDER_THOUSAND_CAP = {1000: 25.0, 2000: 35.0, 3000: 50.0}
UNDER_THOUSAND_CAP_ABOVE = 75.0   # $4,000 and up


def _under_the_thousand(tiers: dict) -> tuple[dict, dict]:
    """(new tiers, {tier: dollars taken off}).

    Everything from $4 under a mark up to the cap over it is squeezed into
    $X,996.00-$X,999.99 in order, so a bigger fence never comes out cheaper
    than a smaller one ($999.00 must not beat $1,002 dropping to $996). Each
    package is checked on its own and never drops to or below the one under it."""
    out, drops = dict(tiers), {}
    floor = 0.0
    for k in ("essential", "signature", "legacy"):
        p = float(out.get(k) or 0)
        mark = int((p + 4) // 1000) * 1000          # the mark this price sits near
        if mark >= 1000:
            cap = UNDER_THOUSAND_CAP.get(mark, UNDER_THOUSAND_CAP_ABOVE)
            lo, hi = mark - 4.0, mark + cap - 0.01   # window that gets squeezed
            if lo <= p <= hi:
                new = round(lo + (p - lo) * 3.99 / (hi - lo), 2)
                if new < p and new > floor:
                    drops[k] = round(p - new, 2)
                    out[k] = new
        floor = out[k]
    return out, drops


def _fmt_rate(rate: float) -> str:
    """Same as the editor's formatRate: $0.99 stays 0.99, $0.987489 is 0.9875."""
    four = f"{rate:.4f}"
    return f"{rate:.2f}" if four.endswith("00") else four.rstrip("0")


def calculate_fence_staining(
    form_data: dict[str, Any],
    zip_code: str = "",
    uplift: float = 1.0,
) -> tuple[float, float, list[dict], dict[str, Any]]:
    """
    Returns (estimate_low, estimate_high, breakdown, meta).
    Signature tier is the primary estimate.

    `uplift` is new-customer pricing (services/new_pricing.py): 1.10 puts
    every rate, surcharge and the minimum job up 10%, so the breakdown lines
    carry the higher numbers too and a VA's edit can't drop back to the old
    price. 1.0 is today's prices.
    """
    m = float(uplift or 1.0) if float(uplift or 1.0) > 0 else 1.0
    linear_feet = float(form_data.get("linear_feet") or 0)
    height = parse_fence_height(str(form_data.get("fence_height", "6ft standard")))
    age_bracket = parse_age_bracket(str(form_data.get("fence_age", "1-6 years")))
    additional_services = str(form_data.get("additional_services", "") or "").strip()
    has_addons = bool(additional_services) and additional_services.lower() not in ("none", "no")
    confident_pct = form_data.get("confident_pct")
    if confident_pct is not None:
        confident = float(confident_pct) >= 80
    else:
        confident = bool(form_data.get("confident", True))
    priority = parse_priority(str(form_data.get("service_timeline", "")))

    zip_str = str(zip_code or form_data.get("zip_code", "") or "").strip()
    zone = get_zone(zip_str)
    zone_surcharge_rate = round((ZONE_SURCHARGES.get(zone) or 0.0) * m, 4)

    sqft = round(linear_feet * height, 2)

    tier_rates = _get_tier_rates()
    size_tiers, min_job = _get_size_config()
    min_job = round(min_job * m, 2)

    if sqft == 0:
        approval_status, approval_reason = "red", "Missing linear feet"
        meta: dict[str, Any] = {
            "zone": zone, "zone_surcharge": zone_surcharge_rate,
            "sqft": 0, "height": height, "age_bracket": age_bracket,
            "has_addons": has_addons, "priority": priority,
            "approval_status": approval_status,
            "approval_reason": approval_reason,
            "tiers": {"essential": 0.0, "signature": 0.0, "legacy": 0.0},
            "size_surcharge_applied": False,
        }
        return 0.0, 0.0, [], meta

    approval_status, approval_reason = get_approval_status(age_bracket, zone, sqft, has_addons, confident)

    rates = tier_rates.get(age_bracket)
    if rates is None and age_bracket == "15plus":
        rates = tier_rates.get("6_15yr")
    if rates is None:
        meta = {
            "zone": zone, "zone_surcharge": zone_surcharge_rate,
            "sqft": sqft, "height": height, "age_bracket": age_bracket,
            "has_addons": has_addons, "priority": priority,
            "approval_status": "red",
            "approval_reason": "Fence 15+ years old",
            "tiers": {"essential": 0.0, "signature": 0.0, "legacy": 0.0},
            "size_surcharge_applied": False,
        }
        return 0.0, 0.0, [], meta

    taper = min((r["essential"] for r in tier_rates.values() if r), default=rates["essential"])
    size_dollars = round(size_surcharge_dollars(sqft, size_tiers, taper) * m, 2)
    if m != 1.0:
        rates = {k: round(v * m, 4) for k, v in rates.items()}
    size_surcharge_applied = size_dollars > 0

    def calc_tier(base_rate: float) -> float:
        return round(sqft * (base_rate + zone_surcharge_rate) + size_dollars, 2)

    tiers = {
        "essential": calc_tier(rates["essential"]),
        "signature": calc_tier(rates["signature"]),
        "legacy": calc_tier(rates["legacy"]),
    }
    # The minimum job: lift Essential to it, and the others by the same
    # dollars so the packages keep their gap.
    min_topup = round(max(0.0, min_job - tiers["essential"]), 2)
    if min_topup:
        tiers = {k: round(v + min_topup, 2) for k, v in tiers.items()}

    tiers, under = _under_the_thousand(tiers)

    mid = tiers["signature"]

    # Expanded breakdown — per-sqft rates for all 3 tiers + surcharges
    # Each tier line is tagged so an edit knows which price it belongs to even
    # if somebody rewords the label. Surcharge lines carry no tag: they apply
    # to every tier. See tiers_from_breakdown().
    breakdown = [
        {"label": f"Essential: ${rates['essential']:.2f}/sqft x {sqft:.0f} sqft",
         "value": round(sqft * rates["essential"], 2),
         "note": f"Base rate for {age_bracket.replace('_', ' ')} fence",
         "tier": "essential"},
        {"label": f"Signature: ${rates['signature']:.2f}/sqft x {sqft:.0f} sqft",
         "value": round(sqft * rates["signature"], 2),
         "note": f"Recommended tier",
         "tier": "signature"},
        {"label": f"Legacy: ${rates['legacy']:.2f}/sqft x {sqft:.0f} sqft",
         "value": round(sqft * rates["legacy"], 2),
         "note": f"Premium tier",
         "tier": "legacy"},
    ]
    # The drop comes off that package's own line, and the label shows the
    # rate that line now works out to, so rate x sqft still equals the line.
    for line in breakdown:
        t = line.get("tier")
        drop = under.get(t)
        if drop and sqft > 0:
            line["value"] = round(line["value"] - drop, 2)
            rate = line["value"] / sqft
            line["rate"], line["qty"] = round(rate, 6), sqft
            line["label"] = f"{t.title()}: ${_fmt_rate(rate)}/sqft x {sqft:.0f} sqft"
            mark = int((tiers[t] + drop + 4) // 1000) * 1000
            line["note"] += f" (rounded under ${mark:,}: ${drop:,.2f} off)"
    if zone_surcharge_rate > 0:
        breakdown.append({
            "label": f"{zone} zone surcharge: +${zone_surcharge_rate:.2f}/sqft",
            "value": round(sqft * zone_surcharge_rate, 2),
            "note": f"Applied to all tiers",
        })
    if size_surcharge_applied:
        breakdown.append({
            "label": f"Small job surcharge ({sqft:.0f} sqft)",
            "value": size_dollars,
            "note": "Setup, wash and drive cost the same on a small fence; steps down as the fence grows",
        })
    if min_topup:
        breakdown.append({
            "label": f"Minimum job (${min_job:,.0f})",
            "value": min_topup,
            "note": "Brings a very small job up to the minimum; applied to all tiers",
        })

    meta = {
        "zone": zone, "zone_surcharge": zone_surcharge_rate,
        "sqft": sqft, "height": height, "age_bracket": age_bracket,
        "has_addons": has_addons, "priority": priority,
        "approval_status": approval_status,
        "approval_reason": approval_reason,
        "tiers": tiers,
        "size_surcharge_applied": size_surcharge_applied,
        "size_surcharge": size_dollars,
        "min_job_topup": min_topup,
        "price_uplift_pct": round((m - 1.0) * 100, 2),
    }

    return mid, mid, breakdown, meta


TIER_KEYS = ("essential", "signature", "legacy")


def tier_of_line(line: dict) -> str | None:
    """Which tier a breakdown line is the base price of, or None for a
    surcharge that applies to every tier.

    Lines generated since Oct 2026 carry a `tier` tag. Older stored estimates
    only have the label, which starts "Essential:", "Signature:" or
    "Legacy:", so that prefix is the fallback."""
    t = str(line.get("tier") or "").strip().lower()
    if t in TIER_KEYS:
        return t
    head = str(line.get("label") or "").strip().lower().split(":", 1)[0].strip()
    return head if head in TIER_KEYS else None


def tiers_from_breakdown(items: list[dict], old_tiers: dict, old_items: list[dict]) -> dict:
    """The three prices, from the breakdown lines.

    A breakdown is one base line per tier plus surcharges that apply to all
    three — the zone, the small-job uplift, anything added by hand. So each
    tier is ITS OWN base line plus every surcharge line. It is not the sum of
    the whole list: that was the bug, and it turned a $1,263.60 Essential into
    $4,389.20 because the Signature and Legacy lines got added in too.

    A tier whose base line was deleted keeps the base it had. A breakdown
    with no tier lines at all (a legacy import, a one-line custom quote)
    falls back to the old rule — the lines sum to Essential and the other
    two keep their ratio to it — because that is the only reading those have.
    """
    bases: dict[str, float] = {}
    extras = 0.0
    for it in items or []:
        t = tier_of_line(it)
        v = float(it.get("value") or 0)
        if t and t not in bases:
            bases[t] = v
        else:
            extras += v

    old = {t: float((old_tiers or {}).get(t) or 0) for t in TIER_KEYS}

    if not bases:
        total = sum(float(it.get("value") or 0) for it in items or [])
        sig_ratio = old["signature"] / old["essential"] if old["essential"] > 0 else 1.16
        leg_ratio = old["legacy"] / old["essential"] if old["essential"] > 0 else 1.50
        return {
            "essential": round(total, 2),
            "signature": round(total * sig_ratio, 2),
            "legacy": round(total * leg_ratio, 2),
        }

    old_extras = sum(
        float(it.get("value") or 0)
        for it in old_items or []
        if tier_of_line(it) is None
    )
    for t in TIER_KEYS:
        if t not in bases:
            bases[t] = max(0.0, old[t] - old_extras)
    return {t: round(bases[t] + extras, 2) for t in TIER_KEYS}


def calculate_estimate(
    service_type: str,
    form_data: dict[str, Any],
    zip_code: str = "",
    uplift: float = 1.0,
) -> tuple[float, float, list[dict], dict[str, Any]]:
    """Top-level dispatcher. `uplift`: services.new_pricing.multiplier(lead)."""
    return calculate_fence_staining(form_data, zip_code, uplift)
