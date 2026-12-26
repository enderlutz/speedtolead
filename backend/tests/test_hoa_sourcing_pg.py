"""HOA sourcing concurrency on a REAL PostgreSQL (row locks, conditional
UPDATEs), not SQLite. Skipped unless HOA_PG_TEST_URL points at a throwaway
local database, e.g. a scratch cluster:

    HOA_PG_TEST_URL=postgresql+psycopg2://hoatest@/hoatest?host=/path/to/sock&port=55432

The schema is dropped and rebuilt for each test. Never point this at a real
database. Bulko is a mock transport; nothing leaves the machine.
"""
import json
import os
import threading
import time

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import hoa_models as hm
from services import hoa_bulko as bk
from services import hoa_outreach as ho
from services import hoa_pipeline as pl

PG_URL = os.environ.get("HOA_PG_TEST_URL", "")
pytestmark = pytest.mark.skipif(not PG_URL, reason="set HOA_PG_TEST_URL to a throwaway local PostgreSQL")
LIVE = "I approve live Bulko verification"


@pytest.fixture
def pg():
    assert "localhost" in PG_URL or "host=/" in PG_URL or "127.0.0.1" in PG_URL, "local throwaway database only"
    import database
    eng = create_engine(PG_URL, pool_size=10, max_overflow=10)
    database.Base.metadata.drop_all(bind=eng)
    database.Base.metadata.create_all(bind=eng)
    yield sessionmaker(bind=eng, autoflush=False)
    eng.dispose()


class SlowJobs:
    """POST /verify/jobs that takes a moment, so racers really overlap."""

    def __init__(self):
        self.posts, self.lock = [], threading.Lock()

    def __call__(self, req: httpx.Request):
        if req.method == "POST" and req.url.path.endswith("/verify/jobs"):
            time.sleep(0.3)
            with self.lock:
                self.posts.append(json.loads(req.content)["name"])
                n = len(self.posts)
            return httpx.Response(201, json={"success": True, "job": {"id": f"vj_{n:04d}"}})
        return httpx.Response(404, json={"success": False, "error": {"code": "not_found"}})


def _api(f):
    return bk.BulkoApi("bulko_live_fullkey_test", http=httpx.MockTransport(f))


def _seed(S, n):
    """n reviewer-approved, never-checked contacts at n companies."""
    from test_hoa_phase2 import _hoa_with_contact
    db = S()
    ids = []
    for i in range(n):
        c, _ = _hoa_with_contact(db, name=f"Pine {i} Community Association", email=f"mgr{i}@pg{i}.test",
                                 contact=f"Pat Tester{i}", company=f"Pg Mgmt {i}", valid=False)
        pl.review_contact(db, c.id, by="alan", decision="approve", reason="named manager on the official page")
        ids.append(c.id)
    db.close()
    return ids


def _race(fns):
    """Run callables at the same instant; return [(ok, value_or_exc)]."""
    barrier, out = threading.Barrier(len(fns)), [None] * len(fns)

    def run(i, fn):
        barrier.wait()
        try:
            out[i] = (True, fn())
        except Exception as e:  # noqa: BLE001
            out[i] = (False, e)
    ts = [threading.Thread(target=run, args=(i, fn)) for i, fn in enumerate(fns)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(30)
    return out


def _in(S, fn):
    def call():
        db = S()
        try:
            return fn(db)
        finally:
            db.close()
    return call


def test_pg_same_job_submitted_twice_at_once_posts_once_and_charges_once(pg):
    S = pg
    ids = _seed(S, 2)
    db = S()
    pl.set_verify_live(db, True, by="alan", confirm=LIVE)
    bk.set_approval(db, by="alan", max_checks=10, note="t")
    j, _ = pl.create_job(db, ids, by="alan", credit_cap=2)
    jid = j.id
    db.close()
    f = SlowJobs()
    res = _race([_in(S, lambda d: pl.submit_job(d, jid, _api(f), by="a").status),
                 _in(S, lambda d: pl.submit_job(d, jid, _api(f), by="b").status)])
    assert sorted(ok for ok, _ in res) == [False, True]
    assert len(f.posts) == 1
    db = S()
    assert db.get(hm.HoaVerifyJob, jid).status == "submitted" and bk.approval(db)["used"] == 2
    db.close()


def test_pg_parallel_jobs_can_never_exceed_the_approved_budget(pg):
    S = pg
    ids = _seed(S, 6)
    db = S()
    pl.set_verify_live(db, True, by="alan", confirm=LIVE)
    bk.set_approval(db, by="alan", max_checks=3, note="three only")
    jobs = [pl.create_job(db, ids[i:i + 2], by="alan", credit_cap=2)[0].id for i in (0, 2, 4)]
    db.close()
    f = SlowJobs()
    res = _race([_in(S, lambda d, x=x: pl.submit_job(d, x, _api(f), by="r").status) for x in jobs])
    db = S()
    used = bk.approval(db)["used"]
    statuses = [db.get(hm.HoaVerifyJob, x).status for x in jobs]
    db.close()
    assert used <= 3 and used == 2 * len(f.posts) and len(f.posts) == 1
    assert statuses.count("submitted") == 1 and statuses.count("authorized") == 2   # losers untouched
    assert sum(1 for ok, _ in res if ok) == 1


def test_pg_one_at_a_time_checker_budget_holds_under_parallel_calls(pg):
    S = pg
    db = S()
    bk.set_approval(db, by="alan", max_checks=2, note="two")
    db.close()
    ok_api = bk.BulkoApi("bulko_live_x", http=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"success": True, "result": {"status": "unknown"}})))
    res = _race([_in(S, lambda d, i=i: bk.BulkoVerifier(d, ok_api).check(f"a{i}@co.test")) for i in range(6)])
    db = S()
    assert bk.approval(db)["used"] == 2 and sum(1 for ok, _ in res if ok) == 2
    db.close()


def test_pg_same_job_authorized_twice_at_once_is_one_job(pg):
    S = pg
    ids = _seed(S, 2)
    res = _race([_in(S, lambda d: pl.create_job(d, ids, by="a", credit_cap=2)[0].id),
                 _in(S, lambda d: pl.create_job(d, list(reversed(ids)), by="b", credit_cap=2)[0].id)])
    assert all(ok for ok, _ in res), res
    assert res[0][1] == res[1][1]
    db = S()
    assert db.query(hm.HoaVerifyJob).count() == 1 and db.query(hm.HoaVerifyMember).count() == 2
    db.close()


def test_pg_results_applied_twice_at_once_apply_once(pg):
    S = pg
    ids = _seed(S, 2)
    db = S()
    j, _ = pl.create_job(db, ids, by="alan", credit_cap=2)
    pl.mark_manual_submitted(db, j.id, by="alan", provider_job_id="vj_pgcsv")
    jid = j.id
    db.close()
    csv = "email,bulko_status\nmgr0@pg0.test,valid\nmgr1@pg1.test,accept_all\n"
    res = _race([_in(S, lambda d: pl.import_results_csv(d, jid, csv, by="a")["result"]),
                 _in(S, lambda d: pl.import_results_csv(d, jid, csv, by="b")["result"])])
    assert sorted(v for _, v in res) == ["applied", "duplicate"], res
    db = S()
    assert db.query(hm.HoaAuditLog).filter_by(action="verify_results_applied").count() == 1
    assert db.query(hm.HoaAuditLog).filter_by(action="mailbox_validation").count() == 2
    db.close()


def test_pg_batch_approved_twice_at_once_is_approved_once(pg):
    S = pg
    db = S()
    pl._set(db, pl.PILOT_MIN_KEY, json.dumps({"value": 1, "by": "test"}))
    db.commit()
    from test_hoa_phase2 import _hoa_with_contact
    _hoa_with_contact(db)
    b = ho.build_batch(db, "pilot", by="alan")
    for m in db.query(hm.HoaBatchMember).filter_by(batch_id=b.id):
        ho.review_member(db, m.id, by="alan", ok=True)
    bid = b.id
    db.close()
    res = _race([_in(S, lambda d: ho.approve_batch(d, bid, by="a").status),
                 _in(S, lambda d: ho.approve_batch(d, bid, by="b").status)])
    assert sorted(ok for ok, _ in res) == [False, True], res
    db = S()
    assert db.query(hm.HoaAuditLog).filter_by(action="approve_batch").count() == 1
    db.close()


def test_pg_stop_button_pressed_during_a_race_blocks_submission(pg):
    S = pg
    ids = _seed(S, 1)
    db = S()
    pl.set_verify_live(db, True, by="alan", confirm=LIVE)
    bk.set_approval(db, by="alan", max_checks=5, note="t")
    jid = pl.create_job(db, ids, by="alan", credit_cap=1)[0].id
    pl.set_kill(db, True, by="alan", reason="stop")
    db.close()
    f = SlowJobs()
    res = _race([_in(S, lambda d: pl.submit_job(d, jid, _api(f), by="x").status) for _ in range(3)])
    assert not any(ok for ok, _ in res) and f.posts == []
    db = S()
    assert db.get(hm.HoaVerifyJob, jid).status == "authorized" and bk.approval(db)["used"] == 0
    db.close()
