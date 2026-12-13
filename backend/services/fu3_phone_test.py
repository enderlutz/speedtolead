"""Follow-up 3's phone test, run inside the live app (Alan, 2026-12-13:
"test the actual application's sending path using my own phone number
before releasing customer sends").

One request = one picture text per named customer, built exactly the way
follow-up 3 builds it for that customer (live AI fence-age read, the real
approved job, its photo, town and finish day, the send moment's wording),
but delivered ONLY to the test contact, through the engine's own send
function (the mycrmsim provider, then the GHL text route, photo on both).
Nothing is sent to the customer and no follow-up run is touched.

It uses the blueprint in the code, not the saved steps, so it works in the
minutes after a deploy and before the steps' rebuild, while every customer's
Sequence B step is held.

Ask by writing SystemConfig "fu3_phone_test_request":
    {"facts_lead_ids": ["<customer lead id>", ...], "to_lead_id": "<test lead id>"}
The next engine tick (within 5 minutes) takes the request (it is removed
first, so it never runs twice), sends, and writes the outcome to
"fu3_phone_test_result".
"""
from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

REQUEST_KEY = "fu3_phone_test_request"
RESULT_KEY = "fu3_phone_test_result"
MAX_TEXTS = 3


def run_if_requested(db) -> dict | None:
    from database import Lead, SystemConfig
    raw = (SystemConfig.get(db, REQUEST_KEY, "") or "").strip()
    if not raw:
        return None
    SystemConfig.set(db, REQUEST_KEY, "")          # taken: never runs twice
    db.commit()
    started = datetime.now(timezone.utc).isoformat()
    try:
        req = json.loads(raw)
    except ValueError:
        req = {}
    to = db.query(Lead).filter(Lead.id == str(req.get("to_lead_id") or "")).first()
    ids = [str(i) for i in (req.get("facts_lead_ids") or [])][:MAX_TEXTS]
    result: dict = {"started": started, "to": getattr(to, "contact_name", "") or "", "texts": []}
    if to is None or not (to.ghl_contact_id or "").strip():
        result["error"] = "no test contact"
    else:
        for lid in ids:
            result["texts"].append(_one(db, lid, to))
    result["finished"] = datetime.now(timezone.utc).isoformat()
    SystemConfig.set(db, RESULT_KEY, json.dumps(result)[:20000])
    db.commit()
    logger.info(f"FU3 phone test: {json.dumps(result)[:1000]}")
    return result


def _one(db, lead_id: str, to) -> dict:
    from database import Lead
    from services import followup_engine as fe
    from services import sequence_b_blueprint as bp
    from services import sequence_b_live as live
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if lead is None:
        return {"lead_id": lead_id, "error": "no such customer"}
    try:
        facts = live.lead_facts(db, lead, now=datetime.now(timezone.utc))
        first = bp.preview(3, facts, live.offer_snapshot(db))[0]
    except Exception as e:  # noqa: BLE001
        return {"lead_id": lead_id, "error": f"render failed: {e}"[:300]}
    m = facts.project_match or {}
    out = {"lead_id": lead_id, "version": first.variant.key, "text": first.rendered.text,
           "blocked": first.blocked, "photos": list(m.get("photos") or []), "town": m.get("city", ""),
           "finish_day": m.get("relative_day", ""), "how": m.get("how", ""), "facts": m.get("facts", {})}
    if first.blocked:
        return out
    pictures = out["photos"] if first.variant.key in bp.GREAT_IDEA_KEYS else []
    if first.variant.key in bp.GREAT_IDEA_KEYS and not pictures:
        out["error"] = "picture version without a picture"
        return out
    ok, msg_id, method, err = fe._family_send(db, None, None, to, "sms", "", first.rendered.text,
                                              f"fu3-phone-test:{uuid.uuid4()}", pictures=pictures)
    db.commit()
    out.update({"sent": bool(ok), "message_id": msg_id, "method": method, "error": err})
    return out
