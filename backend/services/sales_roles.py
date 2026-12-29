"""Who does what on the Sales Command Center (2026-12-28).

  specialist   new leads, call-backs, questions, closing. Alan and Amy (Olga)
  rep          follow-up calls only

A closer box ticked on the Team page wins. Until any is ticked (none is
today), it's system_config `sales_specialists`, else Alan and Amy. Admins can
always see everything. The server checks this on every request.
"""
from __future__ import annotations

KEY = "sales_specialists"
DEFAULT = "alanbonner,olga"


def specialist_names(db) -> set[str]:
    from database import SystemConfig, User
    ticked = {u.username.lower() for u in db.query(User).filter(User.closer.is_(True)).all()
              if not u.disabled and not u.followup_specialist}
    return ticked or {x.strip().lower() for x in (SystemConfig.get(db, KEY, DEFAULT) or DEFAULT).split(",") if x.strip()}


def is_specialist(db, user: dict) -> bool:
    return user.get("role") == "admin" or (user.get("sub") or "").strip().lower() in specialist_names(db)
