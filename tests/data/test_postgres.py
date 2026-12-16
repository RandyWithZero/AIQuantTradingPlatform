"""Run once against a fresh disposable Ops database. Never use a network DSN."""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from threading import Barrier
from uuid import UUID, uuid4

import psycopg
import pytest

from backend.data.outbox import SCOPE, digest, pending, receive, record
from backend.data.quotes import lookup, store

pytestmark = pytest.mark.skipif(os.getenv("DATA01_OPS_TEST") != "1",
                                reason="NOT RUN: requires isolated Ops PostgreSQL fixture")
DSN = "host=/run/data01 port=5432 dbname=data01_test user=data01_test connect_timeout=3"
UP = Path("db/migrations/001_simulator.up.sql").read_text()
DOWN = Path("db/migrations/001_simulator.down.sql").read_text()


def connect():
    return psycopg.connect(DSN, autocommit=True, options="-c timezone=UTC -c statement_timeout=8000")


@pytest.fixture(scope="module", autouse=True)
def migrated():
    with connect() as db:
        assert db.info.host == "/run/data01"
        assert db.execute("SELECT to_regnamespace('data01')").fetchone() == (None,)
        db.execute(UP)
        db.execute(DOWN)
        assert db.execute("SELECT to_regnamespace('data01')").fetchone() == (None,)
        db.execute(UP)


@pytest.fixture
def db(migrated):
    with connect() as connection:
        yield connection


def identify(binding, key):
    """Distinct synthetic original, independent of test order."""
    intent, decision, issuance, _ = binding
    order, risk = intent["payload"], decision["payload"]
    intent["event_id"] = decision["causation_id"] = str(uuid4())
    decision["event_id"] = issuance["decision_event_id"] = str(uuid4())
    risk["decision_id"] = str(uuid4())
    for field in ("reservation_id", "authorization_id"):
        risk[field] = issuance[field] = str(uuid4())
    order["idempotency_key"] = key
    order["intent_id"] = risk["intent_id"] = str(uuid4())
    del order["intent_hash"]
    order["intent_hash"] = risk["intent_hash"] = digest(
        dict(environment="SIMULATOR", account_id="A", payload=order))
    issuance["decision_hash"] = digest(decision)
    return UUID(order["intent_id"])


def test_denied(db, binding, denial):
    intent, _, _, now = binding
    with db.transaction(force_rollback=True):
        assert record(db, SCOPE, intent, denial, None, now) == (True, denial)
        assert UUID(intent["payload"]["intent_id"]) not in pending(db, SCOPE)
        assert record(db, SCOPE, *binding) == (False, denial)


@pytest.mark.parametrize("scope", [("SIMULATOR", "B"), ("PAPER", "A")])
def test_sql_scope(db, binding, scope):
    with pytest.raises(psycopg.errors.CheckViolation), db.transaction():
        db.execute("""INSERT INTO data01.intake (environment, account_id, intent, decision,
                      issuance, issuance_hash) VALUES (%s,%s,%s,%s,%s,%s)""",
                   (*scope, *map(json.dumps, binding[:3]), digest(binding[2])))


def test_replay_conflict_and_history(db, binding):
    iid = identify(binding, "conflict")
    with db.transaction(force_rollback=True):
        assert record(db, SCOPE, *binding)[0]
        intent, decision, grant, _ = binding
        assert record(db, SCOPE, intent, decision, None, grant["expires_at"]) == (False, decision)
        for field, value in (("qty", "11"), ("idempotency_key", "other"), ("intent_id", str(uuid4()))):
            order = dict(intent["payload"], **{field: value})
            del order["intent_hash"]
            order["intent_hash"] = digest(dict(environment="SIMULATOR", account_id="A", payload=order))
            with pytest.raises(ValueError, match="INTENT_CONFLICT"):
                record(db, SCOPE, dict(intent, payload=order), *binding[1:])
        with pytest.raises(psycopg.errors.RaiseException), db.transaction():
            db.execute("DELETE FROM data01.intake WHERE intent_id=%s", (iid,))
        assert iid in pending(db, SCOPE)


def test_crash_before_and_after_commit(db, binding):
    iid = identify(binding, "crash")
    child = """
import json, os, sys, psycopg
from backend.data.outbox import record, SCOPE
db = psycopg.connect(sys.argv[1])
with db.transaction():
    assert record(db, SCOPE, *json.load(sys.stdin))[0]
    if sys.argv[2] == 'H1':
        os._exit(41)
os._exit(42)
"""
    for phase, code in (("H1", 41), ("H2", 42)):
        result = subprocess.run([sys.executable, "-c", child, DSN, phase],
                                input=json.dumps(binding), text=True, timeout=15)
        assert result.returncode == code
        assert (iid in pending(db, SCOPE)) == (phase == "H2")
        assert db.execute("SELECT count(*) FROM data01.intake WHERE intent_id=%s",
                          (iid,)).fetchone()[0] == int(phase == "H2")
    with db.transaction(force_rollback=True):
        assert receive(db, SCOPE, iid) == binding[:3]
    with connect() as restarted:
        assert iid in pending(restarted, SCOPE)
        with restarted.transaction():
            assert receive(restarted, SCOPE, iid) == binding[:3]
    for _ in range(2):
        with db.transaction():
            assert receive(db, SCOPE, iid) is None
            assert not record(db, SCOPE, *binding)[0]
        assert iid not in pending(db, SCOPE)
    with connect() as other, pytest.raises(psycopg.errors.RaiseException):
        other.execute(DOWN)


def test_concurrent_delivery(db, binding):
    iid = identify(binding, "race")
    start = Barrier(2, timeout=8)

    def worker(action):
        with connect() as con, con.transaction():
            start.wait()
            if action == "record":
                return record(con, SCOPE, *binding)[0]
            return receive(con, SCOPE, iid) is not None

    with ThreadPoolExecutor(2) as pool:
        for action in ("record", "receive"):
            assert sorted(pool.map(worker, [action] * 2)) == [False, True]
    assert iid not in pending(db, SCOPE)


def test_point_in_time(db, tick):
    t = tick.as_of
    later = replace(tick, snapshot_id="q2", bid_cents=500, ask_cents=501,
                    adjustment_version="split-2-for-1-v1",
                    received_at=t + timedelta(seconds=1), available_at=t + timedelta(seconds=2))
    with db.transaction(force_rollback=True):
        store(db, SCOPE, later)
        with pytest.raises(ValueError, match="SNAPSHOT_MISSING"):
            lookup(db, SCOPE, "SYNTH", later.received_at)
        store(db, SCOPE, tick)
        assert lookup(db, SCOPE, "SYNTH", later.received_at) == tick
        assert lookup(db, SCOPE, "SYNTH", later.available_at) == later
        bad = replace(later, snapshot_id="q3", bid_cents=502, available_at=t + timedelta(seconds=3))
        store(db, SCOPE, bad)
        with pytest.raises(ValueError, match="QUOTE_CROSSED"):
            lookup(db, SCOPE, "SYNTH", bad.available_at)
        store(db, SCOPE, replace(bad, snapshot_id="q4"))
        with pytest.raises(ValueError, match="SNAPSHOT_AMBIGUOUS"):
            lookup(db, SCOPE, "SYNTH", bad.available_at)


def test_event_cannot_change_role(db, binding):
    with db.transaction(force_rollback=True):
        identify(binding, "original")
        record(db, SCOPE, *binding)
        old_event = binding[1]["event_id"]
        other = identify(binding, "other")
        binding[0]["event_id"] = binding[1]["causation_id"] = old_event
        binding[2]["decision_hash"] = digest(binding[1])
        with pytest.raises(psycopg.errors.UniqueViolation), db.transaction():
            record(db, SCOPE, *binding)
        assert other not in pending(db, SCOPE)


def test_caller_rollback_has_no_partial_effect(db, binding):
    iid = identify(binding, "rollback")
    db.execute("CREATE TEMP TABLE marker (id uuid PRIMARY KEY)")
    with pytest.raises(psycopg.errors.UniqueViolation), db.transaction():
        assert record(db, SCOPE, *binding)[0]
        db.execute("INSERT INTO marker VALUES (%s)", (iid,))
        db.execute("INSERT INTO marker VALUES (%s)", (iid,))
    assert db.execute("SELECT count(*) FROM marker").fetchone() == (0,)
    assert iid not in pending(db, SCOPE)
    with db.transaction(force_rollback=True):
        assert record(db, SCOPE, *binding)[0]
