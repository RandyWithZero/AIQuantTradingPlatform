"""Same-account T1 attempts after CALL abort, before any RECOVER commit."""

import json
import os
import sqlite3
from dataclasses import asdict, replace
from hashlib import sha256
from uuid import uuid4

import pytest

from backend.core.contracts import SCOPE, digest
from backend.data import outbox, quotes
from backend.oms import store
from backend.risk.gate import plan_t1
from backend.risk.model import Keys
from tests.acceptance.simulator import qa03_s05 as recovery
from tests.acceptance.simulator import qa03_s06 as workers
from tests.acceptance.simulator import qa03_s07_s08 as ack
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.oms.conftest import connect
from tests.risk.conftest import ctx, vectors  # noqa: F401


def _other(origin, ctx, call):
    """One extra share fits the unmodified 12-share limit with all ten still held."""
    signal, intent = json.loads(ctx.signal), json.loads(origin.raw)
    trace, correlation, signal_id = (str(uuid4()) for _ in range(3))
    for event in (signal, intent):
        event.update(event_id=str(uuid4()), trace_id=trace, correlation_id=correlation)
        event["payload"]["signal_id"] = signal_id
    signal["payload"]["target_qty"] = "11"
    intent["causation_id"] = signal["event_id"]
    order = intent["payload"]
    order.update(intent_id=str(uuid4()), idempotency_key="qa-unmapped-extra-1", qty="1")
    order.pop("intent_hash")
    order["intent_hash"] = digest(dict(environment=SCOPE[0], account_id=SCOPE[1], payload=order))
    assert order["intent_id"] != call.ref and order["idempotency_key"] != call.source.attempt.key
    keys = Keys(*(str(uuid4()) for _ in range(4)))
    assert set(asdict(keys).values()).isdisjoint(asdict(origin.keys).values())
    book = replace(ctx.portfolio, reserved_cents=10000, recent_orders=1,
                   outstanding=(replace(call.plan.reservation, state="ATTEMPTED"),))
    return q.wire(intent), replace(ctx, signal=q.wire(signal), portfolio=book), keys


def _unchanged(db, origin, ctx, call):
    with db.transaction():
        tx = store.committed(db)
        ack._verify(tx, origin, ctx, call, 3)
        assert tx.state["frozen"] is False and tx.state["reserved"] == 10000
        assert tuple(tx.facts["attempt"]) == tuple(tx.facts["reserve"]) == ("one",)
        assert tx.get("consumed_by") == tx.get("attempt")["attempt_id"] == call.source.attempt.attempt_id
        assert tx.get("reserve")["reservation_id"] == origin.keys.reservation_id
        assert not {"mapping", "release", "qa03_spend"}.intersection(tx.facts)
        assert db.execute("""
            SELECT intent_id::text,authorization_id::text,reservation_id::text FROM data01.outbox
        """).fetchall() == [(call.ref, origin.keys.authorization_id, origin.keys.reservation_id)]
        assert db.execute("SELECT to_regclass('t4_batch')").fetchone() == (None,)
        control = db.execute("SELECT xmin::text,revision,fingerprint FROM oms_control").fetchone()
        return control, len(tx.facts["reserve"]), len(tx.facts["attempt"])


def _entrant(pipe, origin, ctx, call, request):
    raw, current, keys = request
    with pipe, connect(origin.schema) as db:
        def positive_control(tx):
            ack._verify(tx, origin, ctx, call, 3)
            assert tx.state["frozen"] is current.frozen is False
            assert current.portfolio.reserved_cents == tx.state["reserved"]
            held, = current.portfolio.outstanding
            assert held == replace(call.plan.reservation, state=tx.state["status"])
            quote = quotes.lookup(db, SCOPE, "SYNTH", q.sim.START)
            assert quote == current.quote
            seen = q.read_intake(db, raw)
            assert seen.by_key == seen.by_id == ()
            # Compare the pure RISK proposal for this exact request, inside the
            # same lock. Never persist, send or feed its grant to the OMS.
            candidate = plan_t1(raw, current, seen, keys)
            assert candidate.verdict.passed and candidate.reservation.reserved_cents == 1000
            outbox.validate_binding(json.loads(raw), json.loads(candidate.decision),
                                    json.loads(candidate.issuance), current.now)
            pipe.send((os.getpid(), workers._session(db), workers._xid(db), candidate.verdict.reasons))
            assert q.receive(pipe) == "ADMIT"

        with pytest.raises(ValueError) as caught:
            q.issue(db, raw, current, keys, locked_check=positive_control)
        assert caught.value.args == ("ACCOUNT_BUSY",)
        store._idle(db)
        pipe.send(caught.value.args)


def _probe(db, origin, ctx, call, request, waiting, phase, baseline):
    assert _unchanged(db, origin, ctx, call) == baseline
    with workers._worker(_entrant, origin, ctx, call, request) as (pipe, peer):
        pid, session, xid, reasons = q.receive(pipe)
        assert pid == peer.pid and reasons == ()
        assert session.pid not in (waiting.pid, call.backend, workers._session(db).pid)
        assert xid != call.xid and recovery._locked_session(db, origin, session.pid, xid) == session
        pipe.send("ADMIT")
        assert q.receive(pipe) == ("ACCOUNT_BUSY",)
        peer.join(30)
        assert peer.exitcode == 0 and recovery._status(db, xid) == "aborted"
    with connect(origin.schema) as reader:
        after = _unchanged(reader, origin, ctx, call)
        assert after == baseline
    q.emit("WINDOW_REJECTED", phase=phase, peer=pid, session=asdict(session), xid=xid,
           request=json.loads(request[0])["payload"]["intent_id"], risk_reasons=reasons,
           refusal="ACCOUNT_BUSY", control=after[0], spent_by=call.source.attempt.attempt_id,
           added_reservations=after[1] - baseline[1], added_attempts=after[2] - baseline[2],
           reservation=origin.keys.reservation_id, reserved_cents=10000)


def _exercise(db, ctx, vectors, root, case, missing, *, prepare=_other, probe=_probe):
    data = q.INPUT.read_bytes()
    assert sha256(data).hexdigest() == q.CHECKSUM
    qa = json.loads(data)
    scenario, = (s for s in qa["scenarios"] if s["id"] == case)
    assert scenario["input"] == "I" and scenario["oracle"] == "filled_once"
    assert not ctx.portfolio.outstanding
    assert (ctx.portfolio.cash_cents, ctx.portfolio.shares, ctx.portfolio.reserved_cents) == (100000, 0, 0)
    raw, ctx = q.project(qa, ctx, vectors)
    database = recovery._database(db)
    origin = recovery.Origin(database[3], database, recovery._empty(db, root), raw,
                             Keys(*(str(uuid4()) for _ in range(4))))
    with ack._before_recover(db, origin, ctx, root, case) as (pipe, process, call, gateway, local, review, first):
        waiting = ack._waiting(pipe, process, origin, call, case)
        baseline = _unchanged(db, origin, ctx, call)
        counters = gateway.counters("oms")
        request = prepare(origin, ctx, call)
        # The recovering OMS is waiting for its original checkpoint. No sleep,
        # replacement source, new CLAIM or committed freeze can decide the race.
        assert process.is_alive()
        probe(db, origin, ctx, call, request, waiting, "BEFORE_RECOVER", baseline)
        assert process.is_alive()
        ack._check_venue(gateway, call, case, first)
        assert gateway.counters("oms") == counters
        if missing == "intact":
            assert ack._after_wait(db, pipe, process, origin, ctx, call, gateway, local, review,
                                   first, case, qa["executions"]["E1"], stop=True) is None
            with connect(origin.schema) as reader, reader.transaction():
                ack._verify(store.committed(reader), origin, ctx, call, 4)
            return
        if missing == "handoff":
            pipe.send(None)
            assert q.receive(pipe) == ("MISSING_CHECKPOINT", None)
        else:
            assert missing in ("source.db", "checkpoint.db")
            original = root / missing
            saved = root / "preserved.db"
            identity = original.stat()
            assert not saved.exists()
            original.rename(saved)
            pipe.send(first.checkpoint)
            error = q.receive(pipe)
            assert type(error) is sqlite3.OperationalError and "unable to open database" in str(error)
            assert not original.exists() and os.path.samestat(saved.stat(), identity)
        process.join(30)
        assert process.exitcode == 0
        probe(db, origin, ctx, call, request, waiting, "AFTER_" + missing, baseline)
        if missing != "handoff":
            # Only restore the same file for observation after both processes
            # have exited. No recovery, query, reissue or submit follows.
            assert not original.exists()
            saved.rename(original)
            assert os.path.samestat(original.stat(), identity)
        ack._check_venue(gateway, call, case, first)
        assert first.callbacks == (first.outcome.response,)
        final = gateway.counters("oms")
        assert final == counters
        q.emit(case + "_WINDOW", missing=missing, counters=final,
               added_calls=final["C"] - counters["C"], added_submissions=final["S"] - counters["S"],
               source=asdict(first.checkpoint), original_call=call.xid, recovery_session=asdict(waiting))


@pytest.mark.parametrize("missing", ["intact", "handoff", "checkpoint.db", "source.db"])
def test_s07_ack_lost_blocks_new_intent(db, ctx, vectors, tmp_path, missing):
    _exercise(db, ctx, vectors, tmp_path / "s07-window", "S07", missing)


@pytest.mark.parametrize("missing", ["intact", "handoff", "checkpoint.db", "source.db"])
def test_s08_ack_crash_blocks_new_intent(db, ctx, vectors, tmp_path, missing):
    _exercise(db, ctx, vectors, tmp_path / "s08-window", "S08", missing)
