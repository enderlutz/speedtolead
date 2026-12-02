"""Shadow simulation for Sequence B (sales sprint 2026-12-01).

Replays the last N days: every estimate sent in that window is enrolled in
Sequence B in SHADOW mode with its real anchor (the estimate's sent_at), and
the engine is ticked with a fake clock every 15 minutes up to now. The
result is what the dashboard would have sent, blocked or skipped: a JSON
and a CSV next to the database copy (or --out).

Safety:
  - works only on a SQLite file, and on a temporary copy of it (your copy
    is never changed);
  - --dry (the default and the only mode) runs from an empty temp folder so
    backend/.env is never read, blanks every API key in the environment, and
    replaces every GHL send with a function that raises. No network.

Usage:
  backend/.venv/bin/python backend/scripts/shadow_sim.py --db /path/to/copy.db [--days 30]
      [--family B] [--out /path/report] [--as-drafted]

--as-drafted keeps the steps exactly as seeded (all disabled -> every touch
is blocked_unapproved). Without it the temp copy treats every sms/email/call
step as approved (except mail and the two pending day-0 closer calls), which
is the question for the go/no-go: "if Alan approved the drafts, what goes out?"
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent


def _parse(s):
    if not s:
        return None
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except Exception:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", required=True, help="SQLite database file (a copy; it is copied again, never written)")
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--family", default="B", choices=["A", "B"])
    ap.add_argument("--out", default="", help="report path without extension (default: next to --db)")
    ap.add_argument("--as-drafted", action="store_true", help="keep steps disabled as seeded")
    ap.add_argument("--step-minutes", type=int, default=15)
    ap.add_argument("--dry", action="store_true", default=True, help="always on: no network, no credentials")
    args = ap.parse_args(argv)

    src = Path(args.db).resolve()
    if not src.is_file():
        print(f"no such file: {src}", file=sys.stderr)
        return 2
    work = Path(tempfile.mkdtemp(prefix="shadow-sim-"))
    db_copy = work / "sim.db"
    shutil.copy2(src, db_copy)

    # No production credentials: empty cwd (no .env), blank keys, sqlite only.
    os.chdir(work)
    os.environ["DATABASE_URL"] = f"sqlite:///{db_copy}"
    for k in list(os.environ):
        if any(t in k.upper() for t in ("API_KEY", "TOKEN", "SECRET", "PASSWORD")):
            os.environ[k] = ""
    os.environ.setdefault("AUTH_SECRET", "shadow-sim")
    sys.path.insert(0, str(BACKEND))

    import database
    from services import ghl

    def _blocked(*a, **k):
        raise RuntimeError("shadow_sim: network send attempted")
    for name in ("_send_message", "send_sms", "send_email", "send_via_provider", "send_whatsapp",
                 "add_contact_tag", "add_contact_note", "update_opportunity_stage"):
        if hasattr(ghl, name):
            setattr(ghl, name, _blocked)

    database.init_db()
    from database import Estimate, Lead, FollowUpRun, FollowUpEvent, FollowUpStep
    from services import followup_engine as fe
    from services.sequence_seed import seed_sterling_sequences

    db = database.get_db()
    seed_sterling_sequences(db)
    seq = fe.family_sequence(db, args.family)
    if seq is None:
        print(f"no active sequence for family {args.family}", file=sys.stderr)
        return 2
    if not args.as_drafted:
        for st in db.query(FollowUpStep).filter(FollowUpStep.sequence_id == seq.id).all():
            if (st.kind or "") == "mail" or "pending blueprint approval" in (st.message_template or ""):
                continue
            st.enabled = True
            st.approved_at = st.approved_at or "shadow-sim"
            st.approved_by = st.approved_by or "shadow-sim"
        db.commit()

    real_now = datetime.now(timezone.utc)
    since = real_now - timedelta(days=args.days)
    anchors: dict[str, datetime] = {}
    for est in db.query(Estimate).filter(Estimate.sent_at.isnot(None), Estimate.sent_at != "").all():
        d = _parse(est.sent_at)
        if d is None or d < since or d > real_now:
            continue
        if est.lead_id not in anchors or d < anchors[est.lead_id]:
            anchors[est.lead_id] = d
    if not anchors:
        print("no estimates sent in the window")
        return 0

    clock = {"now": min(anchors.values())}
    fe._now_dt = lambda: clock["now"]
    fe._now = lambda: clock["now"].isoformat()

    pending = sorted(anchors.items(), key=lambda kv: kv[1])
    runs: list[str] = []
    step = timedelta(minutes=args.step_minutes)
    skipped_enroll = 0
    while clock["now"] <= real_now:
        while pending and pending[0][1] <= clock["now"]:
            lead_id, anchor = pending.pop(0)
            lead = db.query(Lead).filter(Lead.id == lead_id).first()
            run = fe.enroll(db, lead, args.family, classification=2, anchor_at=anchor.isoformat(),
                            cohort="shadow-sim", mode="shadow") if lead else None
            if run is None:
                skipped_enroll += 1
            else:
                runs.append(run.id)
        fe._SENT_THIS_TICK.clear()
        now_iso = clock["now"].isoformat()
        due = (db.query(FollowUpRun)
               .filter(FollowUpRun.id.in_(runs) if runs else False,
                       FollowUpRun.status.in_(("active", "deferred")),
                       FollowUpRun.next_due_at != "", FollowUpRun.next_due_at <= now_iso)
               .all()) if runs else []
        for r in due:
            fe._advance_run(db, r)
            db.commit()
        clock["now"] += step

    rows = []
    names = {lid: nm for lid, nm in db.query(Lead.id, Lead.contact_name).filter(Lead.id.in_(list(anchors))).all()}
    run_lead = {r.id: r.lead_id for r in db.query(FollowUpRun).filter(FollowUpRun.id.in_(runs)).all()} if runs else {}
    for ev in (db.query(FollowUpEvent).filter(FollowUpEvent.run_id.in_(runs), FollowUpEvent.outcome != "")
               .order_by(FollowUpEvent.created_at).all() if runs else []):
        p = json.loads(ev.payload or "{}")
        lid = run_lead.get(ev.run_id, "")
        rows.append({"at": ev.created_at, "lead_id": lid, "lead_name": names.get(lid, ""),
                     "anchor": anchors.get(lid).isoformat() if lid in anchors else "",
                     "step_position": p.get("step_position"), "kind": p.get("kind", ""),
                     "outcome": ev.outcome, "reason": p.get("reason", ""),
                     "subject": p.get("subject", ""), "body": p.get("body", "")})

    totals: dict[str, int] = {}
    for r in rows:
        totals[r["outcome"]] = totals.get(r["outcome"], 0) + 1
    out_base = Path(args.out) if args.out else src.with_name(f"shadow_sim_{args.family}_{real_now:%Y%m%d_%H%M}")
    report = {"family": args.family, "days": args.days, "leads": len(anchors), "runs": len(runs),
              "not_enrolled": skipped_enroll, "as_drafted": bool(args.as_drafted),
              "totals": totals, "events": rows}
    out_base.with_suffix(".json").write_text(json.dumps(report, indent=2))
    with out_base.with_suffix(".csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else ["at"])
        w.writeheader()
        w.writerows(rows)
    db.close()
    print(json.dumps({k: v for k, v in report.items() if k != "events"}, indent=2))
    print(f"wrote {out_base.with_suffix('.json')} and .csv")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
