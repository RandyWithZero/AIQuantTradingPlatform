"""S03. Race the actual T1 requests, then continue on the sole writer's connection."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import asdict, dataclass, replace
from threading import Barrier, get_ident

from backend.core.contracts import SCOPE, decode
from backend.data import outbox, quotes
from backend.oms import store
from backend.risk.model import Plan
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_entry import fill_once, initial, propose_locked
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.oms.conftest import connect
from tests.risk.conftest import ctx, vectors  # noqa: F401


@dataclass(frozen=True)
class Result:
    thread: int
    backend: int
    arrival: int
    xid: int
    plan: Plan
    read_xmin: str | None
    decision: bytes


class ReplayExit(Exception):
    """Roll back the read-only contender before store.locked can append an audit."""


def request(db, barrier, raw, ctx, keys):
    thread = get_ident()
    pid, = db.execute("SELECT pg_backend_pid()").fetchone()
    arrival = barrier.wait(timeout=15)
    try:
        with store.locked(db, "T1") as tx:
            if tx.revision == 0:
                assert not tx.facts and tx.state["status"] == "EMPTY" and tx.state["reserved"] == 0
                quotes.store(db, SCOPE, ctx.quote)
            quote = quotes.lookup(db, SCOPE, "SYNTH", q.sim.START)
            assert quote == ctx.quote
            plan, seen, backend, xid = propose_locked(tx, raw, replace(ctx, quote=quote), keys)
            assert backend == pid
            if seen is not None:
                assert tx.revision == 1 and tx.state["status"] == "PENDING"
                assert plan.verdict.reasons == ("REPLAY",)
                assert plan.replay_id == json.loads(raw)["payload"]["intent_id"]
                decision = outbox.replay(db, SCOPE, json.loads(raw))
                assert q.wire(decision) == tx.get("originals")["decision"].encode()
                assert tx.get("reserve")["reserved_cents"] == tx.state["reserved"] == 10000
                assert not tx.pending
                raise ReplayExit(Result(thread, pid, arrival, xid, plan, seen, q.wire(decision)))

            assert tx.revision == 0 and plan.verdict.passed and plan.reservation.reserved_cents == 10000
            decision = decode(plan.decision, "RiskDecision")
            grant = json.loads(plan.issuance)
            assert grant["expires_at"] == decision["payload"]["expires_at"] == ctx.mandate.expires_at
            assert grant["authorization_id"] == keys.authorization_id
            assert outbox.record(db, SCOPE, json.loads(raw), decision, grant, ctx.now) == (True, decision)
            tx.add("originals", q.originals(ctx, raw, plan))
            tx.add("binding", plan.binding_hash)
            tx.add("reserve", asdict(plan.reservation))
            tx.state.update(status="PENDING", reserved=plan.reservation.reserved_cents, lease=asdict(q.LEASE))
    except ReplayExit as replay:
        result, = replay.args
    else:
        result = Result(thread, pid, arrival, xid, plan, None, plan.decision)
    store._idle(db)
    return result


def continue_writer(db, winner, qa, raw, ctx, keys, root):
    assert get_ident() == winner.thread
    assert db.execute("SELECT pg_backend_pid()").fetchone() == (winner.backend,)
    plan = winner.plan
    ref = plan.reservation.intent_id
    assert list(map(str, outbox.pending(db, SCOPE))) == [ref]
    with store.locked(db, "RECEIVE") as tx:
        assert tx.revision == 1 and tx.state["reserved"] == 10000 and tx.state["status"] == "PENDING"
        assert tx.get("originals") == q.originals(ctx, raw, plan) and tx.get("consumed_by") is None
        received = outbox.receive(db, SCOPE, ref)
        assert received == (json.loads(raw), json.loads(plan.decision), json.loads(plan.issuance))
        tx.add("work", [ref, ref, keys.authorization_id, keys.reservation_id])
        tx.state["status"] = "READY"
    q.emit("continued", thread=get_ident(), backend=winner.backend, original_xid=winner.xid,
           ref=ref, reservation=keys.reservation_id, lease=asdict(q.LEASE))
    fill_once(db, root, qa, raw, ctx, plan)


def test_s03_concurrent_same_intent(db, ctx, vectors, tmp_path):
    qa, raw, ctx, keys = initial(db, ctx, vectors, "S03", ["concurrent_same_intent_twice", "E1"])
    schema, = db.execute("SELECT current_schema()").fetchone()
    barrier = Barrier(2)
    with ExitStack() as stack:
        # Each worker owns a connection and a thread through the continuation.
        workers = []
        for _ in range(2):
            conn = stack.enter_context(connect(schema))
            pool = stack.enter_context(ThreadPoolExecutor(max_workers=1))
            workers.append((conn, pool))
        pending = [pool.submit(request, conn, barrier, raw, ctx, keys) for conn, pool in workers]
        results = [job.result() for job in pending]
        left, right = results
        assert {left.arrival, right.arrival} == {0, 1}
        assert left.thread != right.thread and left.backend != right.backend and left.xid != right.xid
        index, = (i for i, result in enumerate(results) if result.plan.verdict.passed)
        winner, loser = results[index], results[1 - index]
        xid = str(winner.xid & 0xffffffff)
        assert loser.plan.verdict.reasons == ("REPLAY",) and loser.read_xmin == xid
        assert loser.decision == winner.plan.decision == winner.decision
        assert loser.plan.replay_id == winner.plan.reservation.intent_id
        # Independent H2 read after both outer transactions exited, before any delivery.
        with db.transaction():
            tx = store.committed(db)
            assert tx.revision == 1 and tx.state["reserved"] == 10000
            assert db.execute("SELECT xmin::text, action FROM oms_audit").fetchall() == [(xid, "T1")]
            assert db.execute("SELECT xmin::text, intent, decision FROM data01.intake").fetchall() == [
                (xid, json.loads(raw), json.loads(winner.decision))]
            assert db.execute("SELECT xmin::text, kind FROM oms_fact ORDER BY kind").fetchall() == [
                (xid, name) for name in ("binding", "originals", "reserve")]
            assert q.wire(tx.get("reserve")) == q.wire(asdict(winner.plan.reservation))
            assert tx.get("reserve")["reservation_id"] == keys.reservation_id
            assert db.execute("SELECT * FROM data01.delivery").fetchall() == []
        q.emit("H2", writer=asdict(winner), replay=asdict(loser), reserve=tx.get("reserve"))
        conn, pool = workers[index]
        pool.submit(continue_writer, conn, winner, qa, raw, ctx, keys, tmp_path / "s03").result()
