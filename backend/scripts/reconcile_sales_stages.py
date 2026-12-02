#!/usr/bin/env python3
"""Propose a 5-stage sales_stage for every pipeline lead (sales sprint WS-BE3).

Dry run by default: prints, per current GHL stage, how many leads would land
in each 5-stage value (services/sales_stage.derive_stage). Nothing is written.

    python scripts/reconcile_sales_stages.py            # dry run, from backend/
    python scripts/reconcile_sales_stages.py --apply    # write sales_stage (+ sales_stage_at, audit row)

--apply writes ONLY sales_stage / sales_stage_at and an audit row. It never
changes sales_owner and never calls GHL. Leads that already have a
sales_stage are skipped unless --overwrite.

Never run this against production: it refuses a non-SQLite DATABASE_URL
unless --allow-remote is passed (which needs Alan's go-ahead first).
"""
from __future__ import annotations

import argparse
import os
import sys
from collections import Counter, defaultdict
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="write sales_stage (default: dry run)")
    ap.add_argument("--overwrite", action="store_true", help="also re-derive leads that already have a stage")
    ap.add_argument("--allow-remote", action="store_true", help="permit a non-SQLite database (never production)")
    args = ap.parse_args(argv)

    url = os.environ.get("DATABASE_URL", "")
    if url and not url.startswith("sqlite") and not args.allow_remote:
        print("Refusing: DATABASE_URL is not SQLite. This script never runs against production.")
        return 2

    from database import get_db, Lead
    from services import sales_stage as ss
    from services.pipeline_stages import STAGE_NAME_BY_ID, TOTAL_STAGE_NAME_BY_ID
    from services.pipeline_stages_b import STAGE_NAME_BY_ID_B

    names = {**STAGE_NAME_BY_ID, **{k: f"B: {v}" for k, v in STAGE_NAME_BY_ID_B.items()},
             **{k: f"TOTAL: {v}" for k, v in TOTAL_STAGE_NAME_BY_ID.items()}}

    db = get_db()
    try:
        leads = (db.query(Lead)
                 .filter(Lead.pipeline_version.in_(("v2", "v2b", "v3")))
                 .filter((Lead.is_test.is_(False)) | (Lead.is_test.is_(None)))
                 .filter((Lead.duplicate_of == "") | (Lead.duplicate_of.is_(None)))
                 .all())
        table: dict[str, Counter] = defaultdict(Counter)
        totals: Counter = Counter()
        writes = 0
        for lead in leads:
            proposed = ss.derive_stage(db, lead)
            label = names.get(lead.ghl_pipeline_stage_id or "", lead.ghl_pipeline_stage_id or "(no stage)")
            table[f"[{lead.pipeline_version}] {label}"][proposed] += 1
            totals[proposed] += 1
            if args.apply and (args.overwrite or not (lead.sales_stage or "")) and lead.sales_stage != proposed:
                ss.audit(db, lead.id, actor="reconcile", event="stage", from_value=lead.sales_stage or "",
                         to_value=proposed, reason="reconcile_sales_stages.py")
                lead.sales_stage = proposed
                lead.sales_stage_at = ss._now()
                writes += 1

        cols = list(ss.STAGES)
        print(f"{'current GHL stage':58} " + " ".join(f"{c:>13}" for c in cols))
        for key in sorted(table):
            print(f"{key[:58]:58} " + " ".join(f"{table[key][c]:>13}" for c in cols))
        print(f"{'TOTAL (' + str(len(leads)) + ' leads)':58} " + " ".join(f"{totals[c]:>13}" for c in cols))
        if args.apply:
            db.commit()
            print(f"\nWrote sales_stage on {writes} lead(s). sales_owner and GHL untouched.")
        else:
            print("\nDry run: nothing written. Re-run with --apply to write sales_stage.")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
