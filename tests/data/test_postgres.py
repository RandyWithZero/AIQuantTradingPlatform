"""Run once against a fresh disposable Ops database. Never use a network DSN."""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from threading import Barrier
from uuid import UUID, uuid4

import psycopg
import pytest

from backend.data import outbox
from backend.data.outbox import SCOPE, digest, pending, receive, record, replay
from backend.data.quotes import lookup, store
from caller_fixture import DDL, deliver, delivery_counts, lock_cash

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
        db.execute(DDL)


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
            assert deliver(restarted, iid)
    assert delivery_counts(db, iid) == (1, 1, 1)
    for _ in range(2):
        with db.transaction():
            assert not deliver(db, iid)
            assert not record(db, SCOPE, *binding)[0]
        assert iid not in pending(db, SCOPE)
    with connect() as other, pytest.raises(psycopg.errors.RaiseException):
        other.execute(DOWN)


def test_concurrent_delivery(db, binding, monkeypatch):
    iid = identify(binding, "race")
    start = Barrier(2, timeout=8)

    # Force two prechecks to miss. Deliberately omit the caller lock here to
    # exercise the last line of defence even if a writer violates the lock order.
    validate = outbox.validate_binding

    def both_missed(*args):
        validate(*args)
        start.wait()

    monkeypatch.setattr(outbox, "validate_binding", both_missed)

    def worker(number):
        with connect() as con:
            try:
                with con.transaction():
                    con.execute("INSERT INTO probe.before_insert VALUES (%s)", (number,))
                    assert record(con, SCOPE, *binding) == (True, binding[1])
                return number
            except psycopg.errors.UniqueViolation:
                with con.transaction():
                    lock_cash(con)
                    assert replay(con, SCOPE, binding[0]) == binding[1]
                return None

    def consume(_):
        with connect() as con, con.transaction():
            start.wait()
            return deliver(con, iid)

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(worker, (1, 2)))
        assert results.count(None) == 1
        winner = next(n for n in results if n is not None)
        assert db.execute("SELECT writer FROM probe.before_insert").fetchall() == [(winner,)]
        assert sorted(pool.map(consume, range(2))) == [False, True]
    assert delivery_counts(db, iid) == (1, 1, 1)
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


def test_account_lock_reservation_audit_and_replay(db, binding):
    first, second = binding, deepcopy(binding)
    ids = [identify(first, "cash-1"), identify(second, "cash-2")]
    start = Barrier(2, timeout=8)

    def reserve(index, *, race=False, audit_ok=True):
        iid = ids[index]
        message = (first, second)[index]
        with connect() as con, con.transaction():
            if race:
                start.wait()
            available = lock_cash(con)
            created, decision = record(con, SCOPE, *message)
            if not created:
                return "replayed"
            assert decision["payload"]["reserved_amount"] == "100.00"
            if available < 10000:
                raise ValueError("insufficient synthetic cash")
            con.execute("UPDATE probe.cash SET available=available-10000 "
                        "WHERE environment=%s AND account_id=%s", SCOPE)
            con.execute("INSERT INTO probe.reservation VALUES (%s, 10000)", (iid,))
            con.execute("INSERT INTO probe.audit VALUES (%s, %s)", (iid, audit_ok))
            return "created"

    def evidence():
        return db.execute("""
            SELECT (SELECT available FROM probe.cash),
                   (SELECT count(*) FROM probe.reservation WHERE intent_id=ANY(%s)),
                   (SELECT count(*) FROM probe.audit WHERE intent_id=ANY(%s)),
                   (SELECT count(*) FROM data01.intake WHERE intent_id=ANY(%s)),
                   (SELECT count(*) FROM data01.event_key WHERE intent_id=ANY(%s)),
                   (SELECT count(*) FROM data01.outbox WHERE intent_id=ANY(%s))
        """, (ids,) * 5).fetchone()

    with pytest.raises(psycopg.errors.CheckViolation):
        reserve(0, audit_ok=False)
    assert evidence() == (10000, 0, 0, 0, 0, 0)

    def contender(index):
        try:
            return reserve(index, race=True)
        except ValueError as exc:
            assert str(exc) == "insufficient synthetic cash"
            return "rolled_back"

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(contender, range(2)))
    assert sorted(results) == ["created", "rolled_back"]
    winner = results.index("created")
    assert set(pending(db, SCOPE)).intersection(ids) == {ids[winner]}
    assert evidence() == (0, 1, 1, 1, 2, 1)
    for _ in range(2):
        assert reserve(winner) == "replayed"
        assert evidence() == (0, 1, 1, 1, 2, 1)


def test_late_commit_below_previous_scan(db, binding):
    high = deepcopy(binding)
    low_id = identify(binding, "low")
    high_id = identify(high, "high")
    if low_id > high_id:
        binding, high = high, binding
        low_id, high_id = high_id, low_id
    with connect() as slow, slow.transaction():
        assert record(slow, SCOPE, *binding)[0]
        with db.transaction():
            assert record(db, SCOPE, *high)[0]
        assert set(pending(db, SCOPE)).intersection((low_id, high_id)) == {high_id}
        with db.transaction():
            assert deliver(db, high_id)
    with connect() as restarted:
        assert set(pending(restarted, SCOPE)).intersection((low_id, high_id)) == {low_id}


def test_receive_rollback_crash_and_ack_loss(db, binding):
    iid = identify(binding, "ack-loss")
    with db.transaction():
        assert record(db, SCOPE, *binding)[0]
    with pytest.raises(psycopg.errors.NotNullViolation), db.transaction():
        lock_cash(db)
        assert receive(db, SCOPE, iid) == binding[:3]
        db.execute("INSERT INTO probe.todo VALUES (%s,%s,%s,NULL)", (*SCOPE, iid))
    assert delivery_counts(db, iid) == (0, 0, 0)
    assert iid in pending(db, SCOPE)

    child = """
import os, sys, psycopg
sys.path.insert(0, 'tests/data')
from caller_fixture import deliver
with psycopg.connect(sys.argv[1]) as conn:
    with conn.transaction():
        assert deliver(conn, sys.argv[2])
        if sys.argv[3] == "before":
            os._exit(43)
os._exit(44)
"""
    for phase, code in (("before", 43), ("after", 44)):
        result = subprocess.run([sys.executable, "-c", child, DSN, str(iid), phase], timeout=15)
        assert result.returncode == code
        assert delivery_counts(db, iid) == ((1, 1, 1) if phase == "after" else (0, 0, 0))
        assert (iid in pending(db, SCOPE)) == (phase == "before")

    start = Barrier(2, timeout=8)

    def redeliver(_):
        with connect() as con, con.transaction():
            start.wait()
            return deliver(con, iid)

    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(redeliver, range(2))) == [False, False]
    with connect() as restarted:
        assert delivery_counts(restarted, iid) == (1, 1, 1)
        assert restarted.execute("""
            SELECT intent, decision, issuance FROM probe.todo JOIN data01.inbox
            USING (environment, account_id, intent_id, authorization_id)
            WHERE environment=%s AND account_id=%s AND intent_id=%s
        """, (*SCOPE, iid)).fetchone() == binding[:3]


def test_orphan_receipt_cannot_recreate_work(db, binding):
    iid = identify(binding, "orphan")
    with db.transaction():
        lock_cash(db)
        assert record(db, SCOPE, *binding)[0]
        db.execute("INSERT INTO probe.reservation VALUES (%s, 10000)", (iid,))
    # Inject a caller that committed the receipt without its durable task.
    with db.transaction():
        lock_cash(db)
        assert receive(db, SCOPE, iid) == binding[:3]
    with connect() as restarted:
        with pytest.raises(RuntimeError, match="HOLD_ORPHAN_RECEIPT"), restarted.transaction():
            deliver(restarted, iid)
        assert delivery_counts(restarted, iid) == (1, 1, 0)
        assert iid not in pending(restarted, SCOPE)
        assert restarted.execute("SELECT cents FROM probe.reservation WHERE intent_id=%s",
                                 (iid,)).fetchone() == (10000,)
