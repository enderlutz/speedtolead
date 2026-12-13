"""Property Care: A&T Pressure Washing extras spotted on a Sterling cleaning
visit (brief 2026-12-12, Part A: everything internal, nothing to customers).

The cleaner photographs what could use a cleaning; Alan types the size and
his cost; this module turns that into a price from A&T's price list and checks
it keeps at least 30% profit. One price function for the whole app: the
Pricing page calculator, the pricing screen and (Part B) the customer page all
call price_line().

Money is integer cents, worked out with Decimal so $0.264 a sq ft is never
rounded to $0.26 on the way.
"""
from __future__ import annotations

import copy
import json
import math
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from database import SystemConfig

GUIDE_KEY = "at_price_guide"
GUIDE_LOG_KEY = "at_price_guide_log"
CREW_SWITCH = "property_care_crew_on"     # cleaners see the photo boxes
MARGIN_FLOOR = Decimal("0.30")            # at least 30% profit on every line
PHOTO_PREFIX = "pc_"                      # photo section = pc_<service>

# The eight extras, in the order the cleaner sees them. Keys match the
# pressure-washing job's services where one exists (services/company_cam.py
# PW_SERVICES), so an accepted extra can become a washing job later.
SERVICES: list[dict] = [
    {"key": "house_wash", "label": "House Washing", "hint": ""},
    {"key": "driveway", "label": "Driveway & Walkway Cleaning",
     "hint": "Includes the driveway and the walkway to the front door."},
    {"key": "extra_walkway", "label": "Additional Walkway Cleaning",
     "hint": "Side or backyard walkways, not the front one."},
    {"key": "windows", "label": "Exterior Window Cleaning", "hint": ""},
    {"key": "gutters", "label": "Gutter Cleaning", "hint": ""},
    {"key": "roof", "label": "Roof Washing", "hint": ""},
    {"key": "patio", "label": "Patio Cleaning", "hint": ""},
    {"key": "pool_deck", "label": "Pool Deck Cleaning", "hint": ""},
]
SERVICE_KEYS: tuple[str, ...] = tuple(s["key"] for s in SERVICES)
LABELS: dict[str, str] = {s["key"]: s["label"] for s in SERVICES}

# What Alan types for each service. kind: sqft/lf = a measured size (decimals
# fine), count = whole number, choice = one of the options.
METRICS: dict[str, list[dict]] = {
    "house_wash": [{"key": "sqft", "label": "Living sq ft", "kind": "sqft"},
                   {"key": "stories", "label": "Stories", "kind": "choice", "options": [1, 2]}],
    "driveway": [{"key": "sqft", "label": "Driveway + front walkway sq ft", "kind": "sqft"}],
    "extra_walkway": [{"key": "sqft", "label": "Other walkways sq ft", "kind": "sqft"}],
    "windows": [{"key": "panes_1", "label": "1st floor panes", "kind": "count"},
                {"key": "panes_2", "label": "2nd floor panes", "kind": "count"}],
    "gutters": [{"key": "lf_1", "label": "1st floor gutter ft", "kind": "lf"},
                {"key": "lf_2", "label": "2nd floor gutter ft", "kind": "lf"}],
    "roof": [{"key": "sqft", "label": "Roof surface sq ft (not the footprint)", "kind": "sqft"},
             {"key": "material", "label": "Roof material", "kind": "text"},
             {"key": "pitch", "label": "Pitch", "kind": "text"}],
    "patio": [{"key": "sqft", "label": "Patio sq ft", "kind": "sqft"},
              {"key": "surface", "label": "Surface", "kind": "text"}],
    "pool_deck": [{"key": "sqft", "label": "Pool deck sq ft", "kind": "sqft"},
                  {"key": "surface", "label": "Surface", "kind": "text"}],
}

# A&T's price list from the brief (section 6). Rates are strings so Decimal
# keeps them exact. "reg" = A&T's normal price; it is shown to a customer
# only once Alan ticks that it's A&T's real everyday price.
DEFAULT_GUIDE: dict = {
    "version": 1,
    "regular_is_real": False,
    "visit_min_cents": 20000,          # the least for a separate A&T visit
    "services": {
        "house_wash": {"rates": {"story1": {"label": "1 story, per living sq ft", "pref": "0.20", "reg": "0.24"},
                                 "story2": {"label": "2 stories, per living sq ft", "pref": "0.22", "reg": "0.264"}},
                       "min_pref_cents": 35000, "min_reg_cents": 42000},
        "driveway": {"rates": {"sqft": {"label": "per sq ft", "pref": "0.30", "reg": "0.36"}},
                     "min_pref_cents": 25000, "min_reg_cents": 30000},
        "extra_walkway": {"rates": {"sqft": {"label": "per sq ft", "pref": "0.30", "reg": "0.36"}},
                          "min_pref_cents": 7500, "min_reg_cents": 9000},
        "windows": {"rates": {"floor1": {"label": "1st floor, per pane", "pref": "10", "reg": "12"},
                              "floor2": {"label": "2nd floor, per pane", "pref": "12", "reg": "14.40"}},
                    "min_pref_cents": 20000, "min_reg_cents": 24000},
        "gutters": {"rates": {"floor1": {"label": "1st floor, per ft", "pref": "1.50", "reg": "1.80"},
                              "floor2": {"label": "2nd floor, per ft", "pref": "2.00", "reg": "2.40"}},
                    "min_pref_cents": 18000, "min_reg_cents": 21600},
        "roof": {"rates": {"sqft": {"label": "per roof surface sq ft", "pref": "0.40", "reg": "0.48"}},
                 "min_pref_cents": 55000, "min_reg_cents": 66000},
        "patio": {"rates": {"sqft": {"label": "per sq ft (concrete)", "pref": "0.35", "reg": "0.42"}},
                  "min_pref_cents": 12500, "min_reg_cents": 15000},
        "pool_deck": {"rates": {"sqft": {"label": "per sq ft (concrete)", "pref": "0.40", "reg": "0.48"}},
                      "min_pref_cents": 20000, "min_reg_cents": 24000},
    },
}

DEFAULT_MESSAGE = (
    "Hey {first_name}! While we were out cleaning your fence, we put together some pictures and "
    "pricing for a few other things our sister company, A&T's Pressure Washing, can help with. "
    "Just wanted to save you some time in case you ever need them! [link]"
)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ── The price list ─────────────────────────────────────────────────────────

def _merge(base: dict, over: dict) -> dict:
    """A deep copy of base with over laid on top (never changes base)."""
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        out[k] = _merge(base[k], v) if isinstance(v, dict) and isinstance(base.get(k), dict) else copy.deepcopy(v)
    return out


def load_guide(db) -> dict:
    raw = SystemConfig.get(db, GUIDE_KEY, "")
    try:
        saved = json.loads(raw) if raw else {}
    except ValueError:
        saved = {}
    return _merge(DEFAULT_GUIDE, saved if isinstance(saved, dict) else {})


def _dec(v) -> Decimal:
    try:
        d = Decimal(str(v).strip())
    except (InvalidOperation, ValueError):
        raise ValueError(f"{v!r} isn't a number")
    if not d.is_finite() or d < 0:
        raise ValueError(f"{v!r} must be zero or more")
    return d


def clean_guide(body: dict, current: dict) -> dict:
    """A price list sent from the Pricing page: every rate a number ≥ 0,
    every minimum whole cents ≥ 0. Unknown services are dropped."""
    g = _merge(current, {})
    g["regular_is_real"] = bool(body.get("regular_is_real", current.get("regular_is_real")))
    if "visit_min_cents" in body:
        g["visit_min_cents"] = int(_dec(body["visit_min_cents"]))
    for key, svc in (body.get("services") or {}).items():
        if key not in g["services"] or not isinstance(svc, dict):
            continue
        cur = g["services"][key]
        for rk, rate in (svc.get("rates") or {}).items():
            if rk not in cur["rates"] or not isinstance(rate, dict):
                continue
            for side in ("pref", "reg"):
                if side in rate:
                    cur["rates"][rk][side] = str(_dec(rate[side]))
        for mk in ("min_pref_cents", "min_reg_cents"):
            if mk in svc:
                cur[mk] = int(_dec(svc[mk]))
    g["version"] = int(current.get("version") or 1) + 1
    return g


def save_guide(db, body: dict, actor: str) -> dict:
    g = clean_guide(body, load_guide(db))
    SystemConfig.set(db, GUIDE_KEY, json.dumps(g))
    try:
        log = json.loads(SystemConfig.get(db, GUIDE_LOG_KEY, "[]") or "[]")
    except ValueError:
        log = []
    log.append({"at": now_iso(), "by": actor, "version": g["version"]})
    SystemConfig.set(db, GUIDE_LOG_KEY, json.dumps(log[-50:]))
    return g


def guide_history(db) -> list[dict]:
    try:
        return list(reversed(json.loads(SystemConfig.get(db, GUIDE_LOG_KEY, "[]") or "[]")))
    except ValueError:
        return []


def crew_on(db) -> bool:
    return SystemConfig.get(db, CREW_SWITCH, "").strip().lower() in ("1", "true", "on", "yes")


# ── One service's price ────────────────────────────────────────────────────

def _cents(d: Decimal) -> int:
    return int((d * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _amounts(service: str, metrics: dict, rates: dict) -> tuple[Decimal, Decimal, list[str]]:
    """(preferred, regular) before minimums, in dollars, and what's missing.
    Zero or blank sizes are 'missing', never priced at the minimum."""
    m = metrics or {}
    problems: list[str] = []

    def num(key: str, whole: bool = False) -> Decimal:
        v = m.get(key)
        if v in (None, ""):
            return Decimal(0)
        try:
            d = _dec(v)
        except ValueError as e:
            problems.append(str(e))
            return Decimal(0)
        if whole and d != d.to_integral_value():
            problems.append(f"{key.replace('_', ' ')} must be a whole number")
        return d

    def r(rk: str, side: str) -> Decimal:
        return Decimal(str(rates[rk][side]))

    if service == "house_wash":
        sqft = num("sqft")
        stories = str(m.get("stories") or "").strip()
        if stories not in ("1", "2"):
            problems.append("Pick 1 or 2 stories (3+ is priced by hand)" if stories else "Pick 1 or 2 stories")
            return Decimal(0), Decimal(0), problems
        rk = "story1" if stories == "1" else "story2"
        if sqft <= 0:
            problems.append("Type the living sq ft")
        return sqft * r(rk, "pref"), sqft * r(rk, "reg"), problems
    if service in ("windows", "gutters"):
        a, b = ("panes_1", "panes_2") if service == "windows" else ("lf_1", "lf_2")
        whole = service == "windows"
        q1, q2 = num(a, whole), num(b, whole)
        if q1 + q2 <= 0:
            problems.append("Type the panes" if whole else "Type the gutter feet")
        return (q1 * r("floor1", "pref") + q2 * r("floor2", "pref"),
                q1 * r("floor1", "reg") + q2 * r("floor2", "reg"), problems)
    sqft = num("sqft")
    if sqft <= 0:
        problems.append("Type the sq ft")
    return sqft * r("sqft", "pref"), sqft * r("sqft", "reg"), problems


def price_service(service: str, metrics: dict, guide: dict) -> dict:
    """The list price for one service: preferred and regular, minimums applied
    once to the whole service (both floors together)."""
    if service not in SERVICE_KEYS:
        raise ValueError(f"Unknown service {service!r}")
    svc = guide["services"][service]
    pref, reg, problems = _amounts(service, metrics, svc["rates"])
    if problems:
        return {"priced": False, "problems": problems, "pref_cents": None, "reg_cents": None}
    pref_c = max(int(svc["min_pref_cents"]), _cents(pref))
    reg_c = max(int(svc["min_reg_cents"]), _cents(reg))
    return {"priced": True, "problems": [], "pref_cents": pref_c, "reg_cents": reg_c,
            "at_minimum": pref_c == int(svc["min_pref_cents"]) and _cents(pref) < pref_c}


def max_cost_cents(price_cents: int) -> int:
    """The most the job can cost us and still keep 30%."""
    return math.floor(Decimal(price_cents) * (1 - MARGIN_FLOOR))


def min_safe_price_cents(cost_cents: int) -> int:
    """The least we can charge for this cost and keep 30%, rounded up."""
    return math.ceil(Decimal(cost_cents) / (1 - MARGIN_FLOOR))


def margin_ok(price_cents: int, cost_cents: int) -> bool:
    return price_cents > 0 and Decimal(cost_cents) <= Decimal(price_cents) * (1 - MARGIN_FLOOR)


def _int_or_none(v) -> int | None:
    if v in (None, ""):
        return None
    try:
        d = Decimal(str(v))
    except InvalidOperation:
        return None
    if not d.is_finite() or d < 0:
        return None
    return int(d)


def price_line(service: str, line: dict, guide: dict) -> dict:
    """Everything the pricing screen shows for one service, and whether it is
    ready to offer. `line` is what Alan typed (see PropertyInspection)."""
    line = line or {}
    base = price_service(service, line.get("metrics") or {}, guide)
    out = {"service": service, "label": LABELS[service], **base,
           "metrics": line.get("metrics") or {}, "source": line.get("source") or "",
           "cost_cents": _int_or_none(line.get("cost_cents")), "cost_note": line.get("cost_note") or "",
           "override_cents": _int_or_none(line.get("override_cents")),
           "override_reason": line.get("override_reason") or "",
           "excluded": bool(line.get("excluded")), "exclude_reason": line.get("exclude_reason") or ""}
    problems = list(base["problems"])
    final = base["pref_cents"]
    if out["override_cents"] is not None:
        final = out["override_cents"]
        if not out["override_reason"].strip():
            problems.append("Say why you changed the price")
        if final <= 0:
            problems.append("The price must be more than $0")
    out["final_cents"] = final
    cost = out["cost_cents"]
    if cost is None:
        problems.append("Type your cost")
    elif cost == 0 and not out["cost_note"].strip():
        problems.append("A $0 cost needs a note")
    if final is not None and cost is not None and final > 0:
        out["margin_pct"] = float(((Decimal(final) - cost) / final * 100).quantize(Decimal("0.1")))
        out["max_cost_cents"] = max_cost_cents(final)
        out["min_safe_cents"] = min_safe_price_cents(cost)
        if not margin_ok(final, cost):
            problems.append(f"Under 30% profit: charge at least ${out['min_safe_cents'] / 100:,.2f} or lower the cost")
    else:
        out["margin_pct"] = None
        out["max_cost_cents"] = max_cost_cents(final) if final else None
        out["min_safe_cents"] = min_safe_price_cents(cost) if cost is not None else None
    # The crossed-out normal price: only A&T's real everyday price, only for
    # the same scope, and only when it's actually higher.
    reg = base["reg_cents"]
    out["show_regular"] = bool(guide.get("regular_is_real") and reg and final and reg > final)
    out["savings_cents"] = (reg - final) if out["show_regular"] else 0
    # A small job on its own doesn't pay for a separate trip.
    visit_min = int(guide.get("visit_min_cents") or 0)
    out["needs_bundle"] = bool(final is not None and final < visit_min)
    if service == "roof":
        out["note"] = "Roof jobs: check the material and how it gets washed before you send."
    out["problems"] = [] if out["excluded"] else problems
    out["ready"] = out["excluded"] or not problems
    return out


# ── An inspection ──────────────────────────────────────────────────────────

def services_of(row) -> list[str]:
    try:
        v = json.loads(row.services_json or "[]")
    except ValueError:
        v = []
    return [k for k in SERVICE_KEYS if k in v]


def lines_of(row) -> dict:
    try:
        v = json.loads(row.lines_json or "{}")
    except ValueError:
        v = {}
    return v if isinstance(v, dict) else {}


def priced_lines(row, guide: dict) -> list[dict]:
    lines = lines_of(row)
    return [price_line(s, lines.get(s) or {}, guide) for s in services_of(row)]


def lane(row, lines: list[dict] | None = None) -> str:
    """Where it sits on the Property Care board (Part A lanes)."""
    if row.status == "closed":
        return "closed"
    if row.status != "submitted":
        return "in_progress"
    if row.cant_reason and not services_of(row):
        return "needs_review"
    if not services_of(row):
        return "no_opportunities"
    offered = [ln for ln in (lines or []) if not ln["excluded"]]
    if lines is not None and offered and all(ln["ready"] for ln in offered):
        return "ready_to_send"
    if lines is not None and not offered:
        return "needs_review"
    return "needs_pricing"


LANES: list[dict] = [
    {"key": "needs_pricing", "label": "Needs pricing"},
    {"key": "ready_to_send", "label": "Ready to send"},
    {"key": "needs_review", "label": "Needs review"},
    {"key": "in_progress", "label": "Cleaner still on it"},
    {"key": "no_opportunities", "label": "Nothing to offer"},
    {"key": "closed", "label": "Closed"},
]


def default_message(first_name: str) -> str:
    return DEFAULT_MESSAGE.format(first_name=(first_name or "there").strip() or "there")


def short_address(address: str) -> str:
    return (address or "").split(",")[0].strip()


def alert_text(name: str, address: str, n: int, url: str) -> str:
    # Plain characters only: this goes by SMS.
    where = short_address(address)
    who = f"{name}, {where}" if where else name
    return (f"New property inspection - {who}. {n} service{'s' if n != 1 else ''} to price. "
            f"Here's the link: {url}")
