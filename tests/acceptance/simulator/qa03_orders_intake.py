"""One real stock T1 against idle and CALL-aborted single-account stores."""

import os
from dataclasses import asdict, replace
from time import monotonic, sleep

import pytest

from backend.data.outbox import SCOPE, digest
from backend.oms import store
from backend.oms.market import Observation, Request, validate
from backend.oms.stock import Orders
from tests.acceptance.simulator import qa03_recovery_window as window
from tests.acceptance.simulator import qa03_s05 as recovery
from tests.acceptance.simulator import qa03_s06 as workers
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.oms.conftest import Trial, connect, load
from tests.risk.conftest import ctx, vectors  # noqa: F401


NOW = "2026-01-05T14:30:00.000Z"
EXPIRES = "2026-01-05T14:31:00.000Z"
BODY_HASH = "42e102981b2285cf7e9ab442805a87184f584158234680c3349919ed43488296"


def _request():
    snap = load("contracts/market-v2/examples.json")["US-S"]
    snap.update(qty=1, lots=1, as_of=NOW)
    quote = dict(snapshot=snap, snapshot_id="qa03-window-1",
                 **load("tests/data/market_quotes.json")["books"]["US-S"],
                 received_at=NOW, available_at=NOW, license="SYNTHETIC_ONLY",
                 adjustment_version="raw-v1", delayed=False)
    request = Request("US-S", "us-001", "demo-us", EXPIRES, q.wire(quote))
    assert digest(request.body()) == BODY_HASH
    assert (snap["environment"], snap["account_id"]) == SCOPE == ("SIMULATOR", "A")
    return request


def _prepare(origin, ctx, call):
    request = _request()
    assert ctx.now == NOW
    assert request.intent_id != call.ref and request.key != call.source.attempt.key
    assert origin.keys.reservation_id != "R1" and origin.keys.authorization_id != "A1"
    return request


def _entrant(pipe, database, request):
    with pipe, connect(database[3]) as db:
        assert recovery._database(db) == database and request == _request()
        trial = Trial("US-S", db)
        assert type(trial.orders) is Orders and trial.orders.db is db
        trial.start = trial.now = NOW
        trial.request = request
        trial.approval = replace(trial.approval, intent_hash=BODY_HASH, valid_from=NOW,
                                 expires_at=EXPIRES, amount_minor=1000)
        # Screen the same input even when the occupied account rejects before observe.
        original = validate(request, Observation(trial.approval, NOW, True, False, False, False))
        pipe.send((os.getpid(), workers._session(db), original))
        assert q.receive(pipe) == "INTAKE"
        result = trial.orders.intake(request)
        store._idle(db)
        pipe.send((result, trial.stages, trial.source.calls, trial.source.submissions))


def _wait_for_row(reader, session, table, xid):
    # The parent only locks this account. Require the peer's live xid wait
    # and its own RowShareLock on this exact oms_control relation.
    deadline = monotonic() + 4
    while monotonic() < deadline:
        if reader.execute("""
            SELECT 1 FROM pg_locks w JOIN pg_stat_activity a ON a.pid=w.pid
            WHERE w.pid=%s AND a.datid=%s AND a.backend_start=%s
              AND w.locktype='transactionid' AND NOT w.granted AND w.transactionid::text=%s
              AND EXISTS (SELECT 1 FROM pg_locks r WHERE r.pid=w.pid
                          AND r.locktype='relation' AND r.relation=%s
                          AND r.mode='RowShareLock' AND r.granted)
        """, (session.pid, session.datid, session.backend_start,
              str(int(xid) & 0xffffffff), table)).fetchall() == [(1,)]:
            return
        sleep(0.01)
    raise TimeoutError("INTAKE_ACCOUNT_LOCK_UNPROVEN")


def _run(db, database, request, *, occupied=()):
    assert recovery._database(db) == database
    with workers._worker(_entrant, database, request) as (pipe, peer):
        pid, session, original = q.receive(pipe)
        assert pid == peer.pid and session.pid not in (*occupied, workers._session(db).pid)
        session.verify(database, session.pid)
        assert original["request"] == request.body() and original["qty"] == 1
        assert original["approval"]["intent_hash"] == BODY_HASH
        with connect(database[3]) as reader, db.transaction():
            assert recovery._database(reader) == database
            (row,) = db.execute("""
                SELECT tableoid,revision,state FROM oms_control
                WHERE environment=%s AND account_id=%s FOR UPDATE
            """, SCOPE).fetchall()
            table, revision, state = row
            expected = (3, "ATTEMPTED", 10000) if occupied else (0, "EMPTY", 0)
            assert table == database[4] and state["frozen"] is False
            assert (revision, state["status"], state["reserved"]) == expected
            xid = workers._xid(db)
            pipe.send("INTAKE")
            _wait_for_row(reader, session, table, xid)
            assert not pipe.poll()
        result, stages, calls, submissions = q.receive(pipe)
        peer.join(30)
        assert peer.exitcode == 0
        assert calls == submissions == 0
        assert (result, stages) == (("ACCOUNT_BUSY", []) if occupied else ("CREATED", ["T1"]))
        q.emit("ORDERS_INTAKE", request=BODY_HASH, session=asdict(session), lock_owner=xid,
               table=table, revision=revision, result=result, calls=calls, submissions=submissions)
        return original


def test_one_share_intake_commits_when_idle(db, tmp_path):
    recovery._empty(db, tmp_path / "idle")
    database = recovery._database(db)
    request = _request()
    original = _run(db, database, request)
    with connect(database[3]) as reader, reader.transaction():
        assert recovery._database(reader) == database
        tx = store.committed(reader)
        assert tx.revision == 1 and tx.state["status"] == "PENDING"
        assert tx.state["reserved"] == 1000 and tx.state["frozen"] is False
        outbox = dict(environment=SCOPE[0], account_id=SCOPE[1], route=request.route,
                      intent_id=request.intent_id, ref=request.intent_id, authorization_id="A1",
                      reservation_id="R1", binding_hash=digest(original))
        assert q.wire(tx.facts) == q.wire(dict(origin=dict(one=original), outbox=dict(one=outbox)))
        (xmin,) = reader.execute("SELECT xmin::text FROM oms_control").fetchone()
        assert reader.execute("SELECT DISTINCT xmin::text FROM oms_fact").fetchall() == [(xmin,)]
        assert reader.execute("SELECT seq,action,result,xmin::text FROM oms_audit").fetchall() == [
            (1, "T1", "CREATED", xmin)]
        q.emit("IDLE_COMMIT", request=BODY_HASH, database=database, xmin=xmin, reserved_cents=1000)


def _probe(db, origin, ctx, call, request, waiting, phase, baseline):
    assert window._unchanged(db, origin, ctx, call) == baseline
    _run(db, origin.database, request, occupied=(waiting.pid, call.backend))
    with connect(origin.schema) as reader:
        after = window._unchanged(reader, origin, ctx, call)
        assert after == baseline
    q.emit("INTAKE_REFUSED", phase=phase, request=BODY_HASH, control=after[0],
           reservation=origin.keys.reservation_id, reserved_cents=10000,
           spent_by=call.source.attempt.attempt_id, added_reservations=after[1] - baseline[1],
           added_attempts=after[2] - baseline[2])


@pytest.mark.parametrize("missing", ["intact", "handoff", "checkpoint.db", "source.db"])
def test_s07_orders_intake_blocks_new_intent(db, ctx, vectors, tmp_path, missing):
    window._exercise(db, ctx, vectors, tmp_path / "s07-intake", "S07", missing,
                     prepare=_prepare, probe=_probe)


@pytest.mark.parametrize("missing", ["intact", "handoff", "checkpoint.db", "source.db"])
def test_s08_orders_intake_blocks_new_intent(db, ctx, vectors, tmp_path, missing):
    window._exercise(db, ctx, vectors, tmp_path / "s08-intake", "S08", missing,
                     prepare=_prepare, probe=_probe)
