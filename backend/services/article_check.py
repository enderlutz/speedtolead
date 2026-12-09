"""Is Follow-up #10's approved article still the right, working page?
(2026-12-05). One light GET with a normal phone browser header.

  ok         the page loads at the approved address and still has its title
  broken     confirmed gone: 404/410, or it now redirects somewhere else
  changed    it loads but the approved title is no longer on it (review)
  uncertain  blocked or slow (403, 429, 5xx, timeout): not proof it is gone;
             a person checks before #10 sends

Only "ok" lets #10 go out. Nothing here picks or writes another article.
"""
from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 "
      "(KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1")


@dataclass
class Check:
    status: str            # ok | broken | changed | uncertain
    detail: str = ""
    final_url: str = ""
    http: int = 0


def _same_page(a: str, b: str) -> bool:
    x, y = urlsplit(a), urlsplit(b)
    return (x.scheme, x.netloc.lower(), x.path.rstrip("/")) == (y.scheme, y.netloc.lower(), y.path.rstrip("/"))


def check(url: str, title: str, *, client: httpx.Client | None = None, timeout: float = 15.0) -> Check:
    if not (url or "").startswith("https://"):
        return Check("broken", "not an https address")
    own = client is None
    c = client or httpx.Client(follow_redirects=True, timeout=timeout, headers={"User-Agent": UA})
    try:
        r = c.get(url)
    except httpx.HTTPError as e:
        return Check("uncertain", f"could not reach it: {type(e).__name__}")
    finally:
        if own:
            c.close()
    final = str(r.url)
    if r.status_code in (404, 410):
        return Check("broken", f"page gone ({r.status_code})", final, r.status_code)
    if r.status_code != 200:
        return Check("uncertain", f"site answered {r.status_code}", final, r.status_code)
    if not _same_page(url, final):
        return Check("broken", f"now redirects to {final}", final, 200)
    if title.lower() not in (r.text or "").lower():
        return Check("changed", "loads, but the approved title is missing", final, 200)
    return Check("ok", "", final, 200)
