"""Explicit joint nodes. Each needs its own authorized offline QA-03 database."""

import json
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from hashlib import sha256
from uuid import uuid4

import pytest

from backend.core.ack import AckSender
from backend.core.contracts import decode
from backend.core.t4 import T4
from backend.oms.qa03 import settle
from backend.risk.model import Keys
from backend.simulator.consumption import Receiver, enroll
from backend.simulator.parts_receipts import originals
from tests.acceptance.simulator import qa03_s11_s12 as parts
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_confirmation import check_return
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.core.qa03_ack import factory, financial_rows, slots
from tests.risk.conftest import ctx, vectors  # noqa: F401


@contextmanager
def _order(db, ctx, vectors, root, case):
    data = q.INPUT.read_bytes()
    assert sha256(data).hexdigest() == q.CHECKSUM
    qa = json.loads(data)
    scenario, = (s for s in qa["scenarios"] if s["id"] == case)
    assert scenario["actions"] == ["submit", *(parts.NAMES[i - 1] for i in parts.ORDER[case])]
    raw, ctx = q.project(qa, ctx, vectors)
    plan = q.issue(db, raw, ctx, Keys(*(str(uuid4()) for _ in range(4))))
    with ExitStack() as stack:
        source, ticket = q.dispatch(db, raw, ctx, plan, stack, root)
        cash = qa["initial_state"]["cash"]
        book = q.open_book(db, source, ticket, ctx, raw, plan, cash, parts=True)
        anchor, = db.execute("SELECT revision,fingerprint FROM oms_control").fetchall()
        cut = parts._originals(source, ticket, qa)
        report = replace(ctx.session, principal="sim1", role="LOCAL_SIM", operation="REPORT")
        first = qa["executions"][parts.NAMES[parts.ORDER[case][0] - 1]]["execution_id"]
        t4 = T4(source.origin, plan.binding_hash, report, root, source.config, q.SESSIONS.get,
                cut.checkpoint, cash, first, anchor)
        yield t4, source, book
        source.finish()


@pytest.mark.parametrize("case", ["S11", "S12"])
def test_original_plan_before_intake(db, ctx, vectors, tmp_path, case):
    # Does not require a joint settlement or manufacture a consumption ACK.
    with _order(db, ctx, vectors, tmp_path / case, case) as (t4, source, book):
        plan = originals(t4, case)
        assert tuple(d.sequence for d in plan) == parts.ORDER[case]
        assert tuple(d.verdict for d in plan) == parts.RESULTS[case]
        for d in plan:
            actual = source.request("replay_part", d.sequence)
            if d.sequence in (2, 3):
                other = source.cut.callbacks[(5 - d.sequence) - 1]
                assert other.position == actual.position == 8
                with pytest.raises(ValueError, match="^PART_ACK_CALLBACK$"):
                    d.verify_callback(other)
            d.verify_callback(actual)
            parts._consume(book, d.callback, actual, t4.origin.attempt, d.n, d.sequence, d.verdict)
            assert d.verify_audit(book.audit()[-1]) == decode(actual.raw, "ExecutionReport")["payload"].get(
                "execution_id")
        assert not (t4.root / "consumption").exists()
    assert originals(t4, case) == plan


@pytest.mark.parametrize("ledger_only", [False, True], ids=["joint", "ledger-only"])
def test_enrollment_before_delivery(db, ctx, vectors, tmp_path, ledger_only):
    from tests.core.qa03_parts import parts as initialized

    connect = factory(db)
    with initialized(db, ctx, vectors, tmp_path / "gate", "S12", ledger_only=ledger_only) as state:
        t4, source, view, _ = state
        before = financial_rows(db)
        directory = t4.root / "consumption"
        if ledger_only:
            with pytest.raises(ValueError, match="^PART_ACK_JOINT_REQUIRED$"):
                enroll(connect, t4, view.cursor)
            assert not directory.exists()
        else:
            enroll(connect, t4, view.cursor)
            assert (directory / "source.db").is_file() and (directory / "checkpoint.db").is_file()
        assert not slots(db) and financial_rows(db) == before


@pytest.mark.parametrize("case", ["S11", "S12"])
def test_five_confirmations_after_exit(db, ctx, vectors, tmp_path, case):
    connect = factory(db)
    with _order(db, ctx, vectors, tmp_path / case, case) as (base, source, _):
        t4 = replace(base, parts=case)
        view = t4.initialize(db)
        enroll(connect, t4, view.cursor)
        cut, kept = source.cut, ()
        for n, seq in enumerate(parts.ORDER[case], 1):
            if kept:
                assert Receiver(connect, t4, pending, kept).read() == kept
            callback = source.request("replay_part", seq)
            assert callback == cut.callbacks[seq - 1]
            pending = t4.receive(db, view.cursor, callback)
            view = settle(db, t4, pending)
            before = financial_rows(db)
            previous = slots(db)
            assert len(previous) == n and previous[-1][:3] == (n, pending.operation_id, None)
            inbox = Receiver(connect, t4, pending, kept)
            attempt = AckSender(connect, inbox.deliver).send(t4, pending)
            rows = Receiver(connect, t4, pending, kept).read()
            check_return(attempt, rows[-1])
            assert len(rows) == n and rows[:-1] == kept
            claimed = slots(db)
            assert claimed[:-1] == previous[:-1]
            xid = rows[-1].claim_xid
            assert claimed[-1] == (n, pending.operation_id, str(xid), str(xid & 0xffffffff))
            message = rows[-1].message
            payload = decode(callback.raw, "ExecutionReport")["payload"]
            assert (message.n, message.operation_id, message.intake_xid) == (
                n, pending.operation_id, pending.intake_xids[-1])
            assert (message.callback_id, message.position, message.raw_sha256) == (
                callback.callback_id, callback.position, sha256(callback.raw).hexdigest())
            assert message.execution_id == payload.get("execution_id")
            assert message.verdict == parts.RESULTS[case][n - 1]
            assert financial_rows(db) == before
            assert q.counts(db) == ((1, 1, 0) if n < 3 else (2, 2, 0))
            kept = rows
        assert len({r.receipt_id for r in kept}) == len({r.claim_xid for r in kept}) == 5
        assert len({r.message.operation_id for r in kept}) == 5
        assert len({r.message.callback_id for r in kept}) == (2 if case == "S11" else 5)
        parts._terminal(source, cut, q.committed(db, t4.origin.attempt).revision)
        tip = source.cut.checkpoint
    assert Receiver(connect, t4, pending, kept, tip).read() == kept


@pytest.mark.parametrize("case,stop,reason", [
    pytest.param("S11", 2, "operation", id="same-fill-old-op"),
    pytest.param("S12", 2, "status", id="ack-with-fill-key"),
    pytest.param("S12", 2, "lost", id="ack-return-lost"),
    pytest.param("S12", 3, "swap", id="partial-for-p1"),
    pytest.param("S12", 4, "status", id="filled-with-fill-key"),
    pytest.param("S12", 5, "swap", id="p1-for-partial"),
    pytest.param("S12", 5, "lost", id="partial-return-lost"),
])
def test_stop_before_next(db, ctx, vectors, tmp_path, case, stop, reason):
    connect = factory(db)
    with _order(db, ctx, vectors, tmp_path / case, case) as (base, source, _):
        t4 = replace(base, parts=case)
        view = t4.initialize(db)
        enroll(connect, t4, view.cursor)
        kept = ()
        for n, seq in enumerate(parts.ORDER[case][:stop], 1):
            if kept:
                assert Receiver(connect, t4, pending, kept).read() == kept
            callback = source.request("replay_part", seq)
            pending = t4.receive(db, view.cursor, callback)
            view = settle(db, t4, pending)
            inbox = Receiver(connect, t4, pending, kept)
            if n < stop:
                attempt = AckSender(connect, inbox.deliver).send(t4, pending)
                checked = inbox.read()
                check_return(attempt, checked[-1])
                kept = checked
        prior = financial_rows(db)
        if reason == "swap":
            other = source.cut.callbacks[(5 - seq) - 1]
            assert other.position == callback.position == 8 and other != callback

        def transport(message):
            if reason == "lost":
                inbox.deliver(message)
                raise TimeoutError("ACK_RETURN_LOST")
            if reason == "operation":
                message = replace(message, operation_id=kept[0].message.operation_id)
            elif reason == "status":
                message = replace(message, execution_id="qa-p1")
            else:
                p = decode(other.raw, "ExecutionReport")["payload"]
                message = replace(message, callback_id=other.callback_id,
                                  raw_sha256=sha256(other.raw).hexdigest(),
                                  execution_id=p.get("execution_id"))
            return inbox.deliver(message)

        sender = AckSender(connect, transport)
        if reason == "lost":
            with pytest.raises(TimeoutError, match="^ACK_RETURN_LOST$"):
                sender.send(t4, pending)
            observed = inbox.read()
            assert observed[:-1] == kept and observed[-1].message == sender.attempt.message
        else:
            with pytest.raises(ValueError, match="^ACK_BINDING$"):
                sender.send(t4, pending)
            with pytest.raises(ValueError, match="^ACK_UNCONFIRMED$"):
                inbox.read()
        claimed = slots(db)
        assert not sender.attempt.returned and len(claimed) == stop
        assert claimed[-1][:2] == (stop, pending.operation_id) and claimed[-1][2] is not None
        assert len(kept) == stop - 1 and financial_rows(db) == prior
        assert q.counts(db) == ((1, 1, 0) if stop == 2 else (2, 2, 0))
        local = q.committed(db, t4.origin.attempt)
        left = (6000 if case == "S11" else 4000) if stop == 2 else 0
        assert local.state["reserved"] == left
        assert local.state["status"] == ("PARTIAL" if left else "FILLED")
