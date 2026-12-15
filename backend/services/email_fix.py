"""Fix an email that is obviously mistyped, and say whether one can work
(Alan 2026-12-15: "name@gmailcom" on file stopped a customer's $250 deposit,
Stripe refuses the whole checkout over a bad email).

Only sure things are changed: a missing or doubled dot, a comma for a dot,
".con", a missing @ before a big provider, and the known misspellings listed
here. Anything that could be a real address, or that has two possible
answers, is left exactly as typed. Every lead email goes through
clean_email() (database.Lead), wherever it came from.
"""
from __future__ import annotations

import re

_OK = re.compile(r"^[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*"
                 r"@([A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?\.)+[A-Za-z][A-Za-z0-9-]*[A-Za-z0-9]$")

# The providers nearly every homeowner uses.
_PROVIDERS = ("gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "icloud.com", "aol.com",
              "comcast.net", "sbcglobal.net", "att.net", "bellsouth.net", "verizon.net")
# Misspelled provider names. "hmail" (gmail or hotmail?) and real ones like
# "ymail" and "mail" are left out on purpose.
_NAMES = {
    **dict.fromkeys(("gmial", "gmal", "gmai", "gmil", "gmaill", "gmaiil", "gmsil", "gamil", "gnail", "gmaol",
                     "gmqil", "gmmail", "ggmail", "gmaail", "gimail", "gmali"), "gmail"),
    **dict.fromkeys(("yaho", "yahooo", "yhoo", "yaoo", "yahho", "yhaoo", "yahhoo", "yahoi"), "yahoo"),
    **dict.fromkeys(("hotmai", "hotmial", "hotmal", "hotmil", "hotnail", "hotmaill", "hotmmail", "htomail"), "hotmail"),
    **dict.fromkeys(("outlok", "outloook", "oulook", "outllook", "outlool"), "outlook"),
    **dict.fromkeys(("iclould", "icoud", "iclod", "icloude", "iclous", "icluod"), "icloud"),
    **dict.fromkeys(("comsast", "comcas", "comcsat", "concast"), "comcast"),
    **dict.fromkeys(("sbcgobal", "sbcglobel", "sbcgloabl", "sbcglobl"), "sbcglobal"),
}
# Endings that don't exist, so they can only be a slip for .com / .net.
_ENDINGS = {**dict.fromkeys(("con", "cmo", "ocm", "comm", "coom", "vom", "xom", "cim", "clm"), "com"),
            **dict.fromkeys(("ner", "nte", "nett", "netl"), "net")}
_SQUASHED = {p.replace(".", ""): p for p in _PROVIDERS}
_HOME = {p.split(".")[0]: p for p in _PROVIDERS}


def valid_email(value: str | None) -> bool:
    """Could this address receive mail (right shape, real-looking ending)?"""
    v = value or ""
    return len(v) <= 254 and bool(_OK.match(v))


def _domain(typed: str) -> str:
    d = re.sub(r"\.{2,}", ".", typed.replace(",", ".")).strip(".").lower()
    if "." not in d:
        for name, right in _NAMES.items():               # gmialcom
            if d in (name + "com", name + "net"):
                d = right + d[len(name):]
                break
        return _SQUASHED.get(d, typed)                   # gmailcom
    name, _, end = d.rpartition(".")
    end = _ENDINGS.get(end, end)
    if "." not in name:
        name = _NAMES.get(name, name)
        home = _HOME.get(name)
        # ".co", ".cm" and ".om" are real endings, but nobody's Gmail is on one.
        if home and end in ("co", "cm", "om", "c", "cpm"):
            return home
    return f"{name}.{end}"


def clean_email(value: str | None) -> str:
    """The address with obvious slips fixed; as typed (trimmed) when there is
    nothing sure to fix."""
    typed = (value or "").strip()
    if not typed or valid_email(typed) and _domain(typed.rsplit("@", 1)[1]) == typed.rsplit("@", 1)[1].lower():
        return typed
    v = re.sub(r"^mailto:", "", typed, flags=re.I).strip("<>\"'()[] \t\r\n.,;:")
    v = re.sub(r"@{2,}", "@", v)
    if v.count("@") > 1:                                 # two addresses in one box
        return typed
    if "@" in v:
        local, _, dom = v.partition("@")
        local, dom = local.strip(), dom.strip()
    else:
        low = v.lower()
        hit = next((p for p in ("gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "icloud.com", "aol.com")
                    if low.endswith(p)), "")
        local = v[:-len(hit)].rstrip(". ") if hit else ""
        # "joe2gmail.com": a missed Shift on the @, or a real 2? Not sure, so leave it.
        if not local or local.endswith("2") or local.lower() in ("www", "http://www", "https://www"):
            return typed
        dom = hit
    if re.search(r"\s", local) or re.search(r"\s", dom):
        return typed
    fixed = f"{re.sub(r'[.]{2,}', '.', local).strip('.')}@{_domain(dom)}"
    return fixed if valid_email(fixed) else typed
