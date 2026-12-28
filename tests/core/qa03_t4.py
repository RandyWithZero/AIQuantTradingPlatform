"""Explicit QA-03 nodes. Combine #50 + #51 + Core; one fresh Ops DB per node."""

import json
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, replace
from multiprocessing import get_context

import pytest
from psycopg.errors import LockNotAvailable

from backend.core.contracts import digest
from backend.core.ledger import HistoryError
from backend.core.t4 import T4
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.oms.conftest import connect
from tests.risk.conftest import ctx, vectors  # noqa: F401


@contextmanager
def matched(db, ctx, vectors, root, count):
    """Original I/A1, one submission and match. No hand-built acceptance or callback."""
    qa, ctx, raw, keys, plan = q.prepare("S01" if count == 1 else "S02", count, db, ctx, vectors)
    opening = qa["initial_state"]["cash"]
    with ExitStack() as stack:
        source, ticket = q.dispatch(db, raw, ctx, plan, stack, root)
        initial = q.open_book(db, source, ticket, ctx, raw, plan, opening)
        assert q.economics(initial.account()) == (1000, 0, 100, 0)
        for i in range(count):
            if i:
                q.replay_intent(db, ctx, raw, keys, plan)
            current = q.committed(db, ticket)
            assert not q.source_cut(source, ticket, current.revision)["fills"]
        e1 = qa["executions"]["E1"]
        anchor, = db.execute("SELECT revision,fingerprint FROM oms_control").fetchall()
        assert anchor[0] == current.revision
        fill = source.request("match", (e1["execution_id"], int(e1["quantity_delta"]), e1["price"]))
        report = replace(ctx.session, principal="sim1", role="LOCAL_SIM", operation="REPORT")
        t4 = T4(source.origin, plan.binding_hash, report, root, source.config, q.SESSIONS.get,
                source.cut.checkpoint, opening, e1["execution_id"], anchor)
        before = t4.initialize(db)
        assert before.account == initial.account() and before.posting is None
        yield t4, before, source, fill
        source.finish()


def settle(db, t4, pending):
    with db.transaction():
        result = t4.settle(db, pending)
    return result


def first_writer(schema, t4, pending):
    with connect(schema) as db:
        settle(db, replace(t4, resolve=q.SESSIONS.get), pending)
    # No receipt, book, balance or ACK is sent back to the parent.


def verify(db, t4, fill, view, n):
    t = t4.origin.attempt
    event = json.loads(fill.raw)
    assert view.cursor.applied == view.cursor.received == len(view.receipts) == n
    assert q.economics(view.account) == (900, 10, 0, 1)
    assert view.account["fx_as_of"] is view.account["total_value"] is None
    assert [r["result"] for r in view.receipts] == ["BOOKED"] + ["DUPLICATE"] * (n - 1)
    assert len({r["transaction_id"] for r in view.receipts}) == n
    for i, row in enumerate(view.receipts, 1):
        assert row["received_sequence"] == i and row["callback_id"] == fill.callback_id
        assert row["attempt_id"] == t.attempt_id and row["reservation_id"] == t.reservation_id
        assert row["execution_id"] == "qa-e1" and row["event_hash"] == digest(event)
        assert row["event_id"] == event["event_id"] and row["report_id"] == event["payload"]["report_id"]
        assert row["after"] == view.account
        if i == 1:
            assert q.economics(row["before"]) == (1000, 0, 100, 0)
            assert row["batch"] == dict(execution_id="qa-e1", shares=10,
                                        securities_debit="100.00", cash_credit="100.00")
        else:
            assert row["before"] == row["after"] and row["batch"] is None
    assert asdict(view.posting) == dict(execution_id="qa-e1", n=1, ref=t.ref,
                                        attempt_id=t.attempt_id, reservation_id=t.reservation_id,
                                        transaction_id=view.receipts[0]["transaction_id"], shares=10,
                                        debit_cents=10000, credit_cents=10000, consumed_cents=10000)
    assert len(set(view.cursor.intake_xids)) == n
    assert db.execute("""SELECT n,raw,xmin::text,intake_xid::text
                         FROM t4_inbox ORDER BY n""").fetchall() == [
        (i, fill.raw, str(xid % (1 << 32)), str(xid))
        for i, xid in enumerate(view.cursor.intake_xids, 1)]
    txns = db.execute("""SELECT i.xmin::text,r.xmin::text,b.xmin::text
                         FROM t4_inbox i JOIN t4_receipt r USING(n)
                         LEFT JOIN t4_batch b USING(n) ORDER BY n""").fetchall()
    assert len(txns) == n and len({x for pair in txns for x in pair[:2]}) == 2 * n
    assert txns[0][1] == txns[0][2] and all(row[2] is None for row in txns[1:])
    # This node only posts to Core. The still outstanding OMS reserve is NOT retired.
    local = q.committed(db, t)
    assert local.state["reserved"] == 10000 and local.state["status"] == "OPEN"
    assert "qa03_spend" not in local.facts and "release" not in local.facts
    q.emit("t4_readback", view=asdict(view), insert_transactions=txns,
           oms_reserved_cents=local.state["reserved"], joint_settlement="UNKNOWN")


def final_barrier(db, t4, source, view):
    ticket = t4.origin.attempt
    streams = q.source_cut(source, ticket, q.committed(db, ticket).revision)
    assert streams == q.filled_streams(source.cut)
    assert streams["balances"] == [["USD", view.account["cash"]["USD"]]]
    assert streams["positions"] == [["SYNTH", int(view.account["position"]["qty"])]]
    assert source.cut.checkpoint.revision == 4 + len(view.receipts)
    return source.cut.checkpoint


def test_s01_t4_commit(db, ctx, vectors, tmp_path):
    with matched(db, ctx, vectors, tmp_path / "s01", 1) as (t4, before, source, fill):
        pending = t4.receive(db, before.cursor, fill)
        posted = settle(db, t4, pending)
        tip = final_barrier(db, t4, source, posted)
    observed = t4.observe(db, posted.cursor, final_checkpoint=tip)
    assert observed == posted
    verify(db, t4, fill, observed, 1)


def test_s02_three_deliveries_after_exit(db, ctx, vectors, tmp_path):
    schema, = db.execute("SELECT current_schema()").fetchone()
    with matched(db, ctx, vectors, tmp_path / "s02", 3) as (t4, before, source, fill):
        pending = t4.receive(db, before.cursor, fill)
        child = get_context("spawn").Process(target=first_writer,
                                             args=(schema, replace(t4, resolve=None), pending))
        child.start()
        try:
            child.join(30)
            assert child.exitcode == 0
        finally:
            if child.is_alive():
                child.terminate()
                child.join()
        with connect(schema) as reader:
            first = t4.observe(reader, replace(pending, applied=1))
            verify(reader, t4, fill, first, 1)
        cursor = first.cursor
        for n in (2, 3):
            replay = source.request("replay", 2)
            assert replay == fill
            pending = t4.receive(db, cursor, replay)
            posted = settle(db, t4, pending)
            assert posted.posting == first.posting
            verify(db, t4, fill, posted, n)
            cursor = posted.cursor
        tip = final_barrier(db, t4, source, posted)
    # Both the first T4 writer and the gateway process have exited.
    with connect(schema) as reader:
        recovered = t4.observe(reader, cursor, final_checkpoint=tip)
        assert recovered == posted
        verify(reader, t4, fill, recovered, 3)


def test_h5_rollback_preserves_intake(db, ctx, vectors, tmp_path):
    with matched(db, ctx, vectors, tmp_path / "rollback", 1) as (t4, before, source, fill):
        pending = t4.receive(db, before.cursor, fill)
        with pytest.raises(RuntimeError, match="ROLLBACK_BEFORE_COMMIT"):
            with db.transaction():
                assert t4.settle(db, pending).posting is not None
                raise RuntimeError("ROLLBACK_BEFORE_COMMIT")
        after = t4.observe(db, pending)
        assert after == replace(before, cursor=pending)
        assert db.execute("SELECT * FROM t4_ack_slot").fetchall() == []
        verify(db, t4, fill, settle(db, t4, pending), 1)


@pytest.mark.parametrize("prior,phase", [
    pytest.param(0, "receive", id="receive-first"),
    pytest.param(1, "receive", id="receive-second"),
    pytest.param(2, "receive", id="receive-third"),
    pytest.param(0, "settle", id="settle-first"),
    pytest.param(1, "settle", id="settle-second"),
    pytest.param(2, "settle", id="settle-third"),
])
def test_oms_history_lost_before_write(db, ctx, vectors, tmp_path, prior, phase):
    count = 3 if prior else 1
    with matched(db, ctx, vectors, tmp_path / "lost", count) as (t4, before, source, fill):
        for _ in range(prior):
            before = settle(db, t4, t4.receive(db, before.cursor, fill))
            assert source.request("replay", 2) == fill
        mark = t4.receive(db, before.cursor, fill) if phase == "settle" else before.cursor
        assert t4.observe(db, mark).posting == before.posting
        state = db.execute("SELECT state,revision FROM oms_control").fetchone()
        assert state[0]["reserved"] == 10000 and state[0]["status"] == "OPEN"
        evidence = unchanged_rows(db)
        assert db.execute("DELETE FROM oms_audit WHERE action='T2'").rowcount == 1
        with pytest.raises(ValueError, match="^HISTORY_DAMAGED$"):
            if phase == "receive":
                t4.receive(db, mark, fill)
            else:
                settle(db, t4, mark)
        assert unchanged_rows(db) == evidence
        assert db.execute("SELECT received,applied FROM t4_control").fetchall() == [(mark.received, prior)]
        assert db.execute("SELECT count(*) FROM t4_receipt").fetchone() == (prior,)
        assert db.execute("SELECT count(*) FROM t4_batch").fetchone() == (min(prior, 1),)
        assert db.execute("SELECT state,revision FROM oms_control").fetchone() == state
        assert not db.execute("SELECT 1 FROM oms_fact WHERE kind IN ('release','qa03_spend')").fetchall()
        q.emit("lost_t2", phase=phase, ordinal=prior + 1, cursor=asdict(mark),
               prior_batches=min(prior, 1), oms_reserved_cents=state[0]["reserved"])


def unchanged_rows(db):
    return (db.execute("SELECT xmin::text,* FROM oms_fact ORDER BY kind,identity").fetchall(),
            db.execute("SELECT xmin::text,* FROM t4_inbox ORDER BY n").fetchall(),
            db.execute("SELECT xmin::text,* FROM t4_receipt ORDER BY n").fetchall(),
            db.execute("SELECT xmin::text,* FROM t4_ack_slot ORDER BY n").fetchall(),
            db.execute("SELECT xmin::text,* FROM t4_batch ORDER BY n").fetchall())


@pytest.mark.parametrize("fault", ["pending", "history", "missing", "epoch"])
def test_intake_transaction_before_settle(db, ctx, vectors, tmp_path, fault):
    """D2 is pending. A rewritten D1 or D2 must stop both recovery and posting."""
    schema, = db.execute("SELECT current_schema()").fetchone()
    with matched(db, ctx, vectors, tmp_path / "intake", 3) as (t4, before, source, fill):
        first = settle(db, t4, t4.receive(db, before.cursor, fill))
        mark = t4.receive(db, first.cursor, source.request("replay", 2))
        d1, d2 = mark.intake_xids
        assert first.cursor.intake_xids == (d1,) and d1 != d2
        assert t4.observe(db, mark) == replace(first, cursor=mark)
        if fault == "pending":
            # Only the row version changes.
            assert db.execute("UPDATE t4_inbox SET raw=raw WHERE n=2").rowcount == 1
        elif fault == "history":
            # The two columns now agree with each other but not with the original.
            assert db.execute("UPDATE t4_inbox SET intake_xid=pg_current_xact_id() WHERE n=1").rowcount == 1
        elif fault == "missing":
            mark = replace(mark, intake_xids=(d1,))
        else:
            # Same low 32 bits, wrong full transaction number.
            mark = replace(mark, intake_xids=(d1, d2 + (1 << 32)))
        prior = unchanged_rows(db)
        with connect(schema) as reader:
            with pytest.raises(HistoryError, match="^T4_INTAKE_TRANSACTION$"):
                t4.observe(reader, mark)
        with pytest.raises(HistoryError, match="^T4_INTAKE_TRANSACTION$"):
            settle(db, t4, mark)
        assert unchanged_rows(db) == prior
        assert db.execute("SELECT received,applied FROM t4_control").fetchall() == [(2, 1)]
        assert q.committed(db, t4.origin.attempt).state["reserved"] == 10000


def test_wrong_delivery_stops_before_intake(db, ctx, vectors, tmp_path):
    with matched(db, ctx, vectors, tmp_path / "wrong", 1) as (t4, before, source, fill):
        for field in ("attempt_id", "reservation_id"):
            ticket = replace(t4.origin.attempt, **{field: "other"})
            with pytest.raises(ValueError, match="CONTEXT_MISMATCH"):
                replace(t4, origin=replace(t4.origin, attempt=ticket)).receive(db, before.cursor, fill)
        with pytest.raises(HistoryError, match="T4_MATCH"):
            replace(t4, execution_id="other").receive(db, before.cursor, fill)
        with pytest.raises(HistoryError, match="T4_ATTEMPT"):
            replace(t4, binding_hash="other").receive(db, before.cursor, fill)
        with pytest.raises(HistoryError, match="T4_CALLBACK"):
            t4.receive(db, before.cursor, replace(fill, raw=fill.raw + b" "))
        assert t4.observe(db, before.cursor) == before


def test_protected_until_outer_commit(db, ctx, vectors, tmp_path):
    schema, = db.execute("SELECT current_schema()").fetchone()
    with matched(db, ctx, vectors, tmp_path / "locks", 1) as (t4, before, source, fill):
        pending = t4.receive(db, before.cursor, fill)
        with connect(schema) as other:
            with db.transaction():
                posted = t4.settle(db, pending)
                for statement in ("SELECT * FROM oms_control FOR UPDATE NOWAIT",
                                  "LOCK TABLE oms_audit IN ROW EXCLUSIVE MODE NOWAIT",
                                  "LOCK TABLE oms_fact IN ROW EXCLUSIVE MODE NOWAIT"):
                    with pytest.raises(LockNotAvailable):
                        with other.transaction():
                            other.execute(statement)
                assert t4.observe(other, pending) == replace(before, cursor=pending)
            assert t4.observe(other, posted.cursor) == posted


def test_missing_batch_stops_replay(db, ctx, vectors, tmp_path):
    with matched(db, ctx, vectors, tmp_path / "missing", 3) as (t4, before, source, fill):
        posted = settle(db, t4, t4.receive(db, before.cursor, fill))
        assert source.request("replay", 2) == fill
        assert db.execute("DELETE FROM t4_batch").rowcount == 1
        with pytest.raises(HistoryError, match="T4_BATCH"):
            t4.receive(db, posted.cursor, fill)
        assert db.execute("SELECT received,applied FROM t4_control").fetchall() == [(1, 1)]
        assert db.execute("SELECT count(*) FROM t4_batch").fetchone() == (0,)
        assert q.committed(db, t4.origin.attempt).state["reserved"] == 10000


def test_missing_source_stops_settlement(db, ctx, vectors, tmp_path):
    with matched(db, ctx, vectors, tmp_path / "source", 1) as (t4, before, source, fill):
        pending = t4.receive(db, before.cursor, fill)
        with pytest.raises(ValueError, match="SOURCE_NO_CHECKPOINT"):
            settle(db, replace(t4, checkpoint=None), pending)
        assert t4.observe(db, pending) == replace(before, cursor=pending)
        assert q.committed(db, t4.origin.attempt).state["reserved"] == 10000
