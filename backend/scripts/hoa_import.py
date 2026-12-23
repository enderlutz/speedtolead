"""HOA registry + seed import (brief 2026-12-19). Dry run unless --apply.

  .venv/bin/python scripts/hoa_import.py --db sqlite:////path/to/local.db \\
      --registry-json PRIVATE/registry_download/Sterling_Houston_HOA_Registry_<date>.json \\
      --pilot PRIVATE/seeds/community_pilot_seeds.jsonl \\
      --mgmt PRIVATE/seeds/management_company_seeds.jsonl \\
      --draft PRIVATE/seeds/williamsburg_first_draft.json  [--apply] [--report out.json]

  --fetch instead of --registry-json downloads the public TREC dataset (one
  request to data.texas.gov) and filters it first.

Only local/test SQLite databases are accepted. A Postgres URL (production)
is refused unless --production-approved is also given, which is for the
approved runbook step only. The database URL is never printed.

Seeds live in private storage: they hold real people's work contact
details and never go in this public repo.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys

BACKEND = pathlib.Path(__file__).resolve().parent.parent


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True, help="sqlite:///… for local/test")
    ap.add_argument("--registry-json")
    ap.add_argument("--fetch", action="store_true")
    ap.add_argument("--pilot")
    ap.add_argument("--mgmt")
    ap.add_argument("--draft")
    ap.add_argument("--apply", action="store_true", help="write (default: dry run)")
    ap.add_argument("--report", help="write the counts here (JSON)")
    ap.add_argument("--screen", action="store_true", help="run the automatic contact screening (V2)")
    ap.add_argument("--check-domains", action="store_true",
                    help="with --screen: one free DNS MX lookup per email domain (contacts nobody)")
    ap.add_argument("--production-approved", action="store_true")
    ap.add_argument("--client-watch", help="JSON list of name stems that may be existing clients (private file)")
    ap.add_argument("--client-mgmt", help='JSON {"names": [...], "domains": [...]} of client management '
                    "companies (private file)")
    a = ap.parse_args()

    if not a.db.startswith("sqlite:///") and not a.production_approved:
        print("Refusing: only a local SQLite database is allowed without --production-approved.", file=sys.stderr)
        return 2
    os.environ["DATABASE_URL"] = a.db
    os.environ.setdefault("AUTH_SECRET", "hoa-import-local")
    sys.path.insert(0, str(BACKEND))

    import database
    import hoa_models  # noqa: F401  (registers the HOA tables)
    from services import hoa_import as imp
    from services import hoa_registry as reg

    database.init_db()
    db = database.get_db()
    dry = not a.apply
    report: dict = {"dry_run": dry}
    try:
        if a.fetch or a.registry_json:
            if a.fetch:
                try:
                    raw = reg.fetch_registry()
                except Exception as e:  # stop and report: never import half a registry
                    print(f"REGISTRY BLOCKER: {type(e).__name__}: {e}", file=sys.stderr)
                    report["registry_blocker"] = str(e)
                    raw = None
                rows, summary = reg.filter_registry(raw) if raw else ([], {})
            else:
                data = json.loads(pathlib.Path(a.registry_json).read_text())
                rows, summary = data["records"], data["summary"]
            report["registry_summary"] = summary
            from services import hoa_clients
            if a.client_watch:
                hoa_clients.set_watch_terms(db, json.loads(pathlib.Path(a.client_watch).read_text()), by="cli")
            if a.client_mgmt:
                cm = json.loads(pathlib.Path(a.client_mgmt).read_text())
                hoa_clients.set_client_mgmt(db, cm.get("names", []), cm.get("domains", []), by="cli")
            if not dry and not hoa_clients.client_mgmt(db)["set"]:
                print("Refusing --apply: client management companies are not set up (give --client-mgmt; an "
                      "empty list is allowed only on purpose).", file=sys.stderr)
                return 3
            if (not dry and not hoa_clients.watch_terms(db)
                    and not db.query(hoa_models.HoaClientMapping).first()):
                print("Refusing --apply: existing-client matching is not set up (give --client-watch or review "
                      "mappings first).", file=sys.stderr)
                return 3
            if rows:
                report["registry_import"] = imp.import_registry(db, rows, summary, dry_run=dry, run_by="cli")
        if a.pilot:
            seeds = imp.parse_matrix(pathlib.Path(a.pilot).read_text(), imp.PILOT_FIELDS)
            report["pilot_import"] = imp.import_pilot_seeds(db, seeds, dry_run=dry, run_by="cli")
        if a.mgmt:
            seeds = imp.parse_matrix(pathlib.Path(a.mgmt).read_text(), imp.MGMT_FIELDS)
            report["mgmt_import"] = imp.import_mgmt_seeds(db, seeds, dry_run=dry, run_by="cli")
        if a.screen:
            from services import hoa_eligibility as el
            from services import hoa_outreach as ho
            report["screening"] = el.screen_all(db, by="cli", commit=not dry,
                                                domain_checker=el.dig_mx if a.check_domains else None)
            m = ho.metrics(db)
            report["metrics"] = m
            report["planning"] = ho.planning(db, m["channel_eligible"])
        if dry:
            report["dry_run_audit_rows_kept"] = imp.end_dry_run(db)
        if not dry:
            report["side_research_new"] = imp.seed_side_research(db)
            if a.draft:
                report["draft_new"] = imp.seed_first_draft(db, json.loads(pathlib.Path(a.draft).read_text()))
    finally:
        db.close()
    out = json.dumps(report, indent=2, default=str)
    if a.report:
        pathlib.Path(a.report).write_text(out)
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
