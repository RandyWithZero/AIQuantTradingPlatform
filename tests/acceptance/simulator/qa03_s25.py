"""S25. Resume the original H2 process against the new owner of the same READY."""

import os
from dataclasses import asdict, replace
from time import monotonic, sleep

import pytest

from backend.core.contracts import SCOPE
from backend.data import quotes
from backend.oms import stock, store
from backend.oms.market import check_lease
from backend.risk.dispatch import Lease
from tests.acceptance.simulator import qa03_s05 as recovery
from tests.acceptance.simulator import qa03_s06 as workers
from tests.acceptance.simulator import qa03_s15 as prior
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_confirmation import Confirmations
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.oms.conftest import connect
from tests.risk.conftest import ctx, vectors  # noqa: F401


def _refresh(ctx, now):
    live = prior._tick(ctx, now, now, "s25-quote")
    return replace(live, portfolio=replace(live.portfolio, snapshot_id="s25-positions"))


def _at_lock(pipe, tx, origin):
    # Called inside the actual T2, before its state and fence checks.
    pipe.send((workers._session(tx.db), workers._xid(tx.db), tx.state["status"],
               tx.get("attempt"), prior._snapshot(tx, origin)))
    assert q.receive(pipe) == "CHECK"


def _old(pipe, origin, ctx, root):
    with pipe, connect(origin.schema) as db:
        def opening(tx):
            assert tx.db is db and recovery._empty(db, root) == origin.control
            pipe.send((workers._session(db), workers._xid(db)))
            assert q.receive(pipe) == "COMMIT_T1"

        plan = q.commit_intent(db, origin.raw, ctx, origin.keys, locked_check=opening)
        with db.transaction():
            current = store.committed(db)
            lease = Lease(**current.state["lease"])
            assert lease == q.LEASE and current.state["status"] == "PENDING"
            work, = db.execute("SELECT * FROM data01.outbox").fetchall()
        pipe.send((os.getpid(), plan, lease, tuple(map(str, work))))
        # No open transaction during the pause. Retain this process, connection,
        # authorization and old token. Only the unrelated observations advance.
        live = _refresh(ctx, q.receive(pipe))
        pipe.send((os.getpid(), workers._session(db), lease))
        assert q.receive(pipe) == "CLAIM"
        try:
            q.claim(db, origin.raw, live, plan, worker=lease,
                    before_claim=lambda tx: _at_lock(pipe, tx, origin))
        except q.ClaimDenied as exc:
            fence = exc.fence
            assert exc.current.session.principal == lease.holder
            assert exc.current.now == live.now and exc.current.quote == live.quote
            assert fence.lease == q.SUCCESSOR and fence.state == "READY" and fence.unattempted is True
            assert fence.attempt is fence.attempt_hash is fence.consumed_by is None
            assert exc.verdict.reasons == ("AUTH_SCOPE_MISMATCH",)
            pipe.send(exc.verdict.primary)
        except q.NotReady as exc:
            assert exc.args == ("NOT_READY",)
            pipe.send(str(exc))
        else:
            raise AssertionError("S25_STALE_CLAIM_SUCCEEDED")


def _new(pipe, origin, ctx, root, live, h2, fixture):
    with pipe, connect(origin.schema) as db:
        lease = q.SUCCESSOR
        # T4 binds RECEIVE at seq 2. Install the new fence with that same
        # account lock and commit, before waking the original process.
        with store.locked(db, "RECEIVE") as tx:
            assert workers._pending(db, origin, ctx, root, h2.xid, h2.plan) == h2.work
            assert Lease(**tx.state["lease"]) == q.LEASE
            assert tx.get("attempt") is tx.get("consumed_by") is None
            assert stock._advance_lease(tx, lease, live.now)
            quotes.store(db, SCOPE, live.quote)
            q.receive_work(tx, origin.raw, ctx, origin.keys, h2.plan)
            pipe.send((os.getpid(), workers._session(db), workers._xid(db)))
            assert q.receive(pipe) == "COMMIT_RECEIVE"
        pipe.send("READY")
        assert q.receive(pipe) == "CLAIM"

        def won(attempt):
            pipe.send(attempt)
            assert q.receive(pipe) == "CALL"

        confirmations = Confirmations(origin.schema)
        q.complete(db, root, fixture, live, origin.raw, origin.keys, h2.plan, 1, confirmations,
                   worker=lease, before_claim=lambda tx: _at_lock(pipe, tx, origin), after_claim=won)
        confirmations.require_prefix(1)
        pipe.send(confirmations.t4.origin.attempt)


def _blocked(db, waiter, owner):
    # Both claimants must actually contend on the account row. A pipe message
    # indicating intent to compete cannot establish this ordering.
    deadline = monotonic() + 5
    while monotonic() < deadline:
        row, = db.execute("""
            SELECT datid,backend_start,pg_blocking_pids(pid),wait_event_type
            FROM pg_stat_activity WHERE pid=%s
        """, (waiter.pid,)).fetchall()
        assert row[:2] == (waiter.datid, waiter.backend_start)
        if row[2:] == ([owner.pid], "Lock"):
            q.emit("S25_WAIT", waiter=asdict(waiter), owner=asdict(owner))
            return
        sleep(0.01)
    raise TimeoutError("S25_CONTENTION_UNKNOWN")


def _race(db, origin, root, live, h2, received, old, new, sessions, first):
    with db.transaction():
        tx = store.committed(db)
        recovery._no_dispatch(db, root)
        q.verify_work(tx, live, origin.raw, h2.plan)
        assert tx.revision == 2 and tx.state == dict(
            origin.control[3], status="READY", reserved=10000, last_time=live.now, lease=asdict(q.SUCCESSOR))
        assert tx.get("attempt") is tx.get("consumed_by") is None
        assert recovery._status(db, received) == "committed"
        assert db.execute("SELECT xmin::text FROM oms_control").fetchall() == [
            (str(int(received) & 0xffffffff),)]
        ready = prior._snapshot(tx, origin)

    old.send(live.now)
    assert q.receive(old) == (h2.process, sessions["old"], q.LEASE)
    pipes = {"old": old, "new": new}
    second = "new" if first == "old" else "old"
    pipes[first].send("CLAIM")
    winner = None
    xids = {}
    for name in (first, second):
        pipe = pipes[name]
        session, xid, status, attempt, snapshot = q.receive(pipe)
        assert session == sessions[name] == recovery._locked_session(db, origin, session.pid, xid)
        xids[name] = xid
        if winner is None:
            assert status == "READY" and attempt is None and snapshot == ready
        else:
            assert status == "ATTEMPTED" and attempt == asdict(winner)
        if name == first:
            pipes[second].send("CLAIM")
            _blocked(db, sessions[second], session)
        pipe.send("CHECK")
        result = q.receive(pipe)
        if name == "old":
            assert result == ("AUTH_SCOPE_MISMATCH" if first == "old" else "NOT_READY")
            assert recovery._status(db, xid) == "aborted"
            q.emit("S25_REFUSED", reason=result, status=status, xid=xid, lease=asdict(q.LEASE))
        else:
            winner = result
            assert winner.lease == q.SUCCESSOR and winner.claimed_at == live.now
            assert winner.binding_hash == h2.plan.binding_hash
            assert recovery._status(db, xid) == "committed"
    assert len({h2.xid, received, *xids.values()}) == 4
    with db.transaction():
        tx = store.committed(db)
        recovery._no_dispatch(db, root)
        q.verify_work(tx, live, origin.raw, h2.plan)
        assert tx.state["status"] == "ATTEMPTED" and tx.revision == 3
        assert tx.get("attempt") == asdict(winner) and tx.get("consumed_by") == winner.attempt_id
        if first == "new":
            # The loser's pre-check image must also survive its rollback intact.
            assert prior._snapshot(tx, origin) == snapshot
        assert db.execute("SELECT action,xmin::text FROM oms_audit ORDER BY seq").fetchall() == [
            (action, str(int(xid) & 0xffffffff))
            for action, xid in (("T1", h2.xid), ("RECEIVE", received), ("T2", xids["new"]))]
    q.emit("S25_WINNER", attempt=asdict(winner), claims=xids, original=h2.xid, receive=received)
    return winner


@pytest.mark.parametrize("first", ["old", "new"], ids=["old-first", "new-first"])
def test_s25_h2_takeover(db, ctx, vectors, tmp_path, first):
    root = tmp_path / "s25"
    fixture, case, origin, ctx = prior._start(db, ctx, vectors, root, "S25")
    assert case["actions"] == ["pause_old_executor_H2", "expire_lease", "start_new_executor",
                               "resume_old_executor", "E1"]
    assert case["oracle"] == "filled_once" and fixture["executions"]["E1"]["order_alias"] == "I"
    with workers._worker(_old, origin, ctx, root) as (old, original):
        session, xid = q.receive(old)
        assert recovery._locked_session(db, origin, session.pid, xid) == session
        old.send("COMMIT_T1")
        pid, plan, lease, work = q.receive(old)
        assert pid == original.pid and original.is_alive() and lease == q.LEASE
        with db.transaction():
            assert workers._pending(db, origin, ctx, root, xid, plan) == work
        h2 = workers.H2(pid, session.pid, xid, plan, work)
        q.emit("S25_H2", process=pid, session=asdict(session), xid=xid, work=work, lease=asdict(lease))
        now = q.sim.timestamp(30001)
        assert ctx.now < lease.expires_at < now < ctx.mandate.expires_at
        with pytest.raises(ValueError, match="^LEASE_INVALID$"):
            check_lease(lease, now)
        live = _refresh(ctx, now)
        with workers._worker(_new, origin, ctx, root, live, h2, fixture) as (new, successor):
            new_pid, other, received = q.receive(new)
            assert new_pid == successor.pid != pid and other.pid != session.pid
            assert recovery._locked_session(db, origin, other.pid, received) == other
            new.send("COMMIT_RECEIVE")
            assert q.receive(new) == "READY"
            winner = _race(db, origin, root, live, h2, received, old, new,
                           {"old": session, "new": other}, first)
            original.join(30)
            assert original.exitcode == 0
            new.send("CALL")
            assert new.poll(180), "S25_OUTCOME_UNKNOWN"
            ticket = new.recv()
            successor.join(30)
            assert successor.exitcode == 0
    assert (ticket.owner, ticket.epoch, ticket.attempt_id) == ("worker2", 2, winner.attempt_id)
    assert ticket.ref == plan.reservation.intent_id and ticket.reservation_id == origin.keys.reservation_id
    with connect(origin.schema) as reader, reader.transaction():
        assert recovery._database(reader) == origin.database
        final = store.committed(reader)
        assert final.state["status"] == "FILLED" and final.state["reserved"] == 0
        assert final.get("attempt") == asdict(winner) and final.get("consumed_by") == ticket.attempt_id
        assert final.get("originals") == q.originals(ctx, origin.raw, plan)
        assert q.counts(reader) == (1, 1, 0)
        assert reader.execute("SELECT received,applied FROM t4_control").fetchall() == [(1, 1)]
        q.check_writes(reader)
