"""A paid bill as a real PDF file (Alan, 2026-12-15: "make sure the receipt
is savable to their files"). Same paper as the receipt page
(frontend/src/components/InvoiceSheet.tsx): letterhead, numbers, lines,
totals. `info` is what api/stripe_pay.pay_info returns."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

W, H, L, R = 612, 792, 54, 558
INK, MUTED, RULE, GOLD = (0.07, 0.07, 0.06), (0.42, 0.41, 0.39), (0.89, 0.88, 0.87), (0.79, 0.59, 0.18)
HOW = {"card": "card", "link": "card", "apple_pay": "Apple Pay", "google_pay": "Google Pay",
       "us_bank_account": "bank account", "cashapp": "Cash App", "klarna": "Klarna", "affirm": "Affirm",
       "amazon_pay": "Amazon Pay", "check": "check", "cash": "cash", "zelle": "Zelle", "quickbooks": "QuickBooks"}
BUSINESS = {
    "sterling": ("STERLING", "Fence Staining", "Sterling Fence Staining", "346-589-7877", "sterlingfencetx.com"),
    "at": ("A&T'S", "Pressure Washing", "A&T's Pressure Washing", "", "atpressurewash.com"),
}


def _money(n: float) -> str:
    return f"-${abs(n):,.2f}" if n < 0 else f"${n:,.2f}"


def _day(iso: str) -> str:
    try:
        d = datetime.fromisoformat((iso or "").replace("Z", "+00:00"))
    except ValueError:
        return ""
    if d.tzinfo:
        d = d.astimezone(ZoneInfo("America/Chicago"))
    return f"{d.strftime('%B')} {d.day}, {d.year}"


def _plain(s) -> str:
    """The built-in PDF fonts know Western letters only."""
    s = str(s or "")
    for a, b in (("’", "'"), ("‘", "'"), ("“", '"'), ("”", '"'), ("–", "-"),
                 ("—", "-"), ("−", "-"), ("•", "-"), (" ", " ")):
        s = s.replace(a, b)
    return s.encode("latin-1", "ignore").decode("latin-1").strip()


def filename(info: dict) -> str:
    num = "".join(c for c in str(info.get("invoice_number") or "") if c.isalnum() or c == "-")
    name = BUSINESS["at" if info.get("brand") == "at" else "sterling"][2].replace("&", "").replace("'", "").replace(" ", "-")
    return f"{name}-Receipt{'-' + num if num else ''}.pdf"


def build(info: dict) -> bytes:
    import fitz
    doc = fitz.open()
    page = doc.new_page(width=W, height=H)
    y = 64.0
    mark, sub, biz, phone, site = BUSINESS["at" if info.get("brand") == "at" else "sterling"]

    def put(x, text, size=10.5, bold=False, color=INK, right=False):
        text = _plain(text)
        font = "hebo" if bold else "helv"
        if right:
            x -= fitz.get_text_length(text, fontname=font, fontsize=size)
        page.insert_text((x, y), text, fontsize=size, fontname=font, color=color)

    def wrap(text, width, size=10.5, bold=False):
        out, line = [], ""
        for w in _plain(text).split():
            t = f"{line} {w}".strip()
            if line and fitz.get_text_length(t, fontname="hebo" if bold else "helv", fontsize=size) > width:
                out.append(line)
                line = w
            else:
                line = t
        return out + ([line] if line else [])

    def rule(color=RULE):
        page.draw_line((L, y), (R, y), color=color, width=0.8)

    def room(need):
        nonlocal page, y
        if y + need > H - 60:
            page = doc.new_page(width=W, height=H)
            y = 64.0

    put(L, mark, 13, True)
    put(R, "Receipt", 20, right=True)
    y += 15
    put(L, sub, 10, color=MUTED)
    put(R, "PAID", 10, True, right=True)
    y += 14
    rule(GOLD)
    y += 24

    paid_on, issued = _day(info.get("paid_at") or ""), _day(info.get("date") or "")
    for k, v in (("Invoice number", info.get("invoice_number")), ("Date issued", issued), ("Date paid", paid_on or issued)):
        if v:
            put(L, k, color=MUTED)
            put(L + 110, v)
            y += 16
    y += 14

    who = str(info.get("name") or info.get("first_name") or "").title()
    left = [biz, "Cypress, Texas", phone, site]
    right = [who, *wrap(info.get("address") or "", R - 320)]
    put(L, "From", 9, color=MUTED)
    put(320, "Bill to", 9, color=MUTED)
    left, right = [x for x in left if x], [x for x in right if x]
    top = y
    for x, rows in ((L, left), (320, right)):
        y = top + 15
        for i, t in enumerate(rows):
            put(x, t, bold=i == 0, color=INK if i == 0 else MUTED)
            y += 14
    y = top + 15 + 14 * max(len(left), len(right)) + 18

    amount = float(info.get("amount") or 0)
    put(L, f"{_money(amount)} paid{' on ' + paid_on if paid_on else ''}", 15, True)
    y += 28

    items = info.get("items") or []
    lines = [i for i in items if not i.get("total_discount")]
    whole = [i for i in items if i.get("total_discount")]
    if not lines:
        lines = [{"name": info.get("label") or "Payment", "description": info.get("description") or "",
                  "amount": amount + float(info.get("credit") or 0)}]
    put(L, "Description", 9, color=MUTED)
    put(R, "Amount", 9, color=MUTED, right=True)
    y += 7
    rule(INK)
    for i in lines:
        name, desc = wrap(i.get("name") or "", 370, bold=True), wrap(i.get("description") or "", 370, 9.5)
        qty, off = i.get("qty") or 1, float(i.get("discount") or 0)
        room(22 + 14 * len(name) + 13 * len(desc) + (13 if qty != 1 else 0) + (13 if off else 0))
        y += 19
        put(R, _money(float(i.get("amount") or 0)), right=True)
        for n, t in enumerate(name):
            y += 14 if n else 0
            put(L, t, bold=True)
        for t in desc:
            y += 13
            put(L, t, 9.5, color=MUTED)
        if qty != 1:
            y += 13
            put(L, f"{qty} x {_money(float(i.get('unit_price') or 0))}", 9.5, color=MUTED)
        if off:
            y += 13
            put(L, i.get("discount_label") or "Discount", 9.5, color=MUTED)
            put(R, _money(-off), 9.5, color=MUTED, right=True)
        y += 9
        rule()

    subtotal = sum(float(i.get("amount") or 0) for i in lines)
    off = sum(float(i.get("discount") or 0) for i in lines)
    credit = float(info.get("credit") or 0)
    totals = [("Subtotal", subtotal)] + ([("Discounts", -off)] if off else [])
    totals += [(i.get("name") or "Discount", -abs(float(i.get("amount") or 0))) for i in whole]
    totals += [("Previously paid", -credit)] if credit else []
    room(18 * len(totals) + 120)
    y += 6
    for k, v in totals:
        y += 17
        put(340, k, color=MUTED)
        put(R, _money(v), right=True)
    y += 9
    page.draw_line((340, y), (R, y), color=INK, width=0.8)
    y += 18
    put(340, "Total paid", 12, True)
    put(R, _money(amount), 12, True, right=True)

    y += 44
    rule()
    how = HOW.get(str(info.get("method") or ""), "")
    for t in (f"Paid in full{' by ' + how if how else ''}. Keep this receipt for your records.",
              f"Questions? Call or text {phone}." if phone else "Questions? Reply to our text.",
              f"Thank you for choosing {biz}."):
        y += 16
        put(L, t, 9.5, color=MUTED)
    doc.set_metadata({"title": f"{biz} receipt", "author": biz})
    out = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return out
