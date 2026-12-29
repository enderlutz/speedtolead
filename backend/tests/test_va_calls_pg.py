"""test_va_calls.py again on a REAL PostgreSQL, plus people racing each other.
Skipped unless SALES_PG_TEST_URL is a throwaway local database (same recipe as
test_hoa_sourcing_pg.py). The schema is dropped and rebuilt for each test."""
import os
import threading

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import test_va_calls as base
from test_va_calls import *  # noqa: F401,F403

PG_URL = os.environ.get("SALES_PG_TEST_URL", "")
pytestmark = pytest.mark.skipif(not PG_URL, reason="set SALES_PG_TEST_URL to a throwaway local PostgreSQL")
N = 6


@pytest.fixture(scope="module")
def engine():
    assert "host=/" in PG_URL or "localhost" in PG_URL or "127.0.0.1" in PG_URL, "local throwaway database only"
    e = create_engine(PG_URL, pool_size=10, max_overflow=10)
    yield e
    e.dispose()


@pytest.fixture
def db(engine, monkeypatch):
    import database
    database.Base.metadata.drop_all(bind=engine)
    database.Base.metadata.create_all(bind=engine)
    make = sessionmaker(bind=engine, autoflush=False)
    monkeypatch.setattr(database, "_engine", engine)
    monkeypatch.setattr(database, "_SessionLocal", make)
    s = make()
    yield s
    type(s).close(s)


def race(fn):
    import database
    gate, got = threading.Barrier(N), []

    def run(i):
        s = database._SessionLocal()
        try:
            gate.wait()
            got.append(fn(s, i))
        except Exception as e:  # noqa: BLE001
            got.append(e)
        finally:
            s.close()
    ts = [threading.Thread(target=run, args=(i,)) for i in range(N)]
    [t.start() for t in ts], [t.join() for t in ts]
    return got


def test_workers_syncing_at_once_make_each_call_once(db):
    for i in range(8):
        base.touch(db, base.enroll(db, base.lead(db, f"L{i}")), 6)
    got = race(lambda s, i: base.va_calls.sync(s, base.T.now))
    assert not [g for g in got if isinstance(g, Exception)], got
    assert sum(g["made"] for g in got) == 8 == db.query(base.VaCall).count()


def test_many_reps_one_customer(db):
    l = base.lead(db)
    base.touch(db, base.enroll(db, l), 6)
    base.go(db)
    cid = base.one(db, l, 6).id
    got = race(lambda s, i: base.va_calls.start_call(s, cid, f"rep{i}", base.T.now))
    assert sum(1 for g in got if g == {"ok": True}) == 1, got


def test_the_rep_and_the_ai_ask_at_once_makes_one_call_back(db):
    l = base.lead(db)

    def ask(s, i):
        row = s.get(base.Lead, l.id)
        out = base.va_calls.hand_over(s, row, reason="dogs", actor="x", source="ai" if i % 2 else "rep", key=f"k{i % 2}")
        s.commit()
        return out
    race(ask)
    assert db.query(base.TaskFollowUp).filter_by(lead_id=l.id, kind="closer_handback", status="pending").count() == 1


def test_two_overlapping_lists_approved_at_once_start_each_customer_once(db):
    for i in range(3):
        base.quote(db, base.lead(db, f"L{i}"), 1500)
    ids = [base.look(db)["batch_id"] for _ in range(N)]
    base.SystemConfig.set(db, "historical_recovery_on", "true")
    db.commit()
    race(lambda s, i: base.reactivation.approve(s, ids[i], count=3, actor="a", now=base.T.now))
    assert db.query(base.FollowUpRun).count() == 3
