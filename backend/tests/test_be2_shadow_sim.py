"""The shadow simulation runs on a SQLite copy, offline, and reports what
Sequence B would have done (sales sprint 2026-12-01)."""
import json
import os
import subprocess
import sys
import textwrap
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

BACKEND = Path(__file__).resolve().parent.parent

MAKE_DB = textwrap.dedent("""
    import os, sys, uuid
    from datetime import datetime, timedelta, timezone
    sys.path.insert(0, sys.argv[2])
    os.environ["DATABASE_URL"] = "sqlite:///" + sys.argv[1]
    import database
    database.init_db()
    from database import Lead, Estimate
    db = database.get_db()
    now = datetime.now(timezone.utc)
    for i, days in enumerate((3, 12)):
        lid = str(uuid.uuid4())
        at = (now - timedelta(days=days)).isoformat()
        db.add(Lead(id=lid, contact_name="Sim Person %d" % i, ghl_contact_id=str(uuid.uuid4()),
                    pipeline_version="v2", status="new", created_at=at, contact_email="sim@example.com"))
        db.add(Estimate(id=str(uuid.uuid4()), lead_id=lid, status="sent", sent_at=at,
                        inputs="{}", breakdown="[]", tiers="{}", created_at=at))
    db.commit()
""")


def test_shadow_sim_reports_without_sending(tmp_path):
    src = tmp_path / "copy.db"
    env = {k: v for k, v in os.environ.items() if k != "DATABASE_URL"}
    subprocess.run([sys.executable, "-c", MAKE_DB, str(src), str(BACKEND)], check=True, env=env,
                   cwd=tmp_path, capture_output=True)
    before = src.read_bytes()
    out = tmp_path / "report"
    r = subprocess.run([sys.executable, str(BACKEND / "scripts" / "shadow_sim.py"), "--db", str(src),
                        "--days", "30", "--out", str(out), "--step-minutes", "60"],
                       env=env, capture_output=True, text=True, timeout=240)
    assert r.returncode == 0, r.stderr[-2000:]
    assert src.read_bytes() == before  # the copy given is never written
    rep = json.loads((tmp_path / "report.json").read_text())
    assert rep["runs"] == 2
    outs = rep["totals"]
    assert outs.get("shadow", 0) >= 3
    assert "sent" not in outs and "failed" not in outs
    assert (tmp_path / "report.csv").exists()
    # never two texts/emails to one lead on one HOUSTON day. The times are
    # UTC, so grouping by the first 10 characters (the UTC date) wrongly
    # joined a 6 PM text and the next day's 5 PM text when the test ran in
    # the evening.
    houston = ZoneInfo("America/Chicago")
    seen = {}
    for e in rep["events"]:
        if e["outcome"] == "shadow" and e["kind"] in ("sms", "email"):
            day = datetime.fromisoformat(e["at"]).astimezone(houston).date().isoformat()
            k = (e["lead_id"], day)
            seen[k] = seen.get(k, 0) + 1
    assert seen and max(seen.values()) == 1
