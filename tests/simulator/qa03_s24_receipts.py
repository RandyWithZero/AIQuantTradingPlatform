"""Explicit S24 receiver nodes. The four-delivery path needs Relay's joint spend."""

from dataclasses import replace
from hashlib import sha256

import pytest

from backend.core.ack import AckSender
from backend.core.contracts import SCOPE, decode
from backend.oms.qa03 import settle
from backend.risk.dispatch import existing_access
from backend.simulator.consumption import Receiver, enroll
from backend.simulator.parts_receipts import deliveries
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_confirmation import check_return
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.core.qa03_ack import factory, financial_rows, slots
from tests.core.qa03_s24_t4 import _first
from tests.risk.conftest import ctx, vectors  # noqa: F401


def _state(db):
    return financial_rows(db), db.execute("SELECT xmin::text,* FROM t4_s24_cut ORDER BY rev").fetchall()


def test_s24_enroll_original_three(db, ctx, vectors, tmp_path):
    t4, source, _, _ = _first(db, ctx, vectors, tmp_path / "S24", ledger_only=False)
    initial = t4.initialize(db)
    before = _state(db)
    connect = factory(db)
    with pytest.raises(ValueError, match="^PART_ACK_JOINT_REQUIRED$"):
        enroll(connect, replace(t4, ledger_only=True), initial.cursor)
    assert not (t4.root / "consumption").exists()
    enroll(connect, t4, initial.cursor)
    first, = deliveries(t4)
    assert (first.n, first.sequence, first.verdict) == (1, 2, "BOOKED")
    ack, p1, partial = source.cut.callbacks
    assert first.callback == p1 and partial.position == p1.position == 8
    with pytest.raises(ValueError, match="^PART_ACK_PREFIX$"):
        deliveries(replace(t4, s24_callbacks=(ack, partial, p1)))
    assert not slots(db) and _state(db) == before


def _observe(connect, t4, view):
    with connect() as reader:
        assert t4.observe(reader, view.cursor) == view
        n = view.cursor.applied
        assert q.counts(reader) == (min(n, 2), min(n, 2), 0)
        tx = q.committed(reader, t4.origin.attempt)
        assert tx.state["reserved"] == (6000 if n == 1 else 0)
        assert tx.state["status"] == ("PARTIAL" if n == 1 else "FILLED")
        assert tx.revision == t4.oms_anchor[0] + n


def _advance(db, connect, t4, view, source, pending, kept, fault):
    t4 = t4.advance_s24(db, view.cursor, source.cut.checkpoint)
    _observe(connect, t4, view)
    box = Receiver(connect, t4, pending, kept)
    before = _state(db), slots(db)
    if fault == "missing":
        with pytest.raises(ValueError, match="^ACK_PREFIX$"):
            replace(box, retained=()).read()
    elif fault == "send":
        with pytest.raises(ValueError, match="^ACK_S24_PHASE$"):
            box.deliver(kept[0].message)
    elif fault == "prefix":
        # Relabel the retained D1 using a different original at the same position.
        other = source.cut.callbacks[2]
        altered = replace(kept[0].message, callback_id=other.callback_id,
                          raw_sha256=sha256(other.raw).hexdigest())
        with pytest.raises(ValueError, match="^ACK_PREFIX$"):
            replace(box, retained=(replace(kept[0], message=altered),)).read()
    else:
        assert box.read() == kept
        assert deliveries(t4)[0].callback == source.cut.callbacks[1] == t4.s24_callbacks[1]
    assert (_state(db), slots(db)) == before
    return t4


def _confirm(db, connect, t4, pending, kept, source, fault):
    box = Receiver(connect, t4, pending, kept)
    before, prior = _state(db), slots(db)
    n = pending.received
    assert len(prior) == n and prior[-1][:3] == (n, pending.operation_id, None)

    def transport(message):
        if fault == "lost":
            box.deliver(message)
            raise TimeoutError("ACK_RETURN_LOST")
        other = source.cut.callbacks[3 if n == 4 else 2]
        assert other.position == message.position == 8 and other.callback_id != message.callback_id
        # D3/D4 are both STATUS with no execution ID. Change just one field.
        if fault == "id":
            return box.deliver(replace(message, callback_id=other.callback_id))
        return box.deliver(replace(message, raw_sha256=sha256(other.raw).hexdigest()))

    sender = AckSender(connect, transport if fault else box.deliver)
    if fault == "lost":
        with pytest.raises(TimeoutError, match="^ACK_RETURN_LOST$"):
            sender.send(t4, pending)
        rows = box.read()
        assert not sender.attempt.returned and sender.attempt.response is None
        assert rows[-1].message == sender.attempt.message
        with pytest.raises(ValueError, match="^ACK_NOT_RETURNED$"):
            check_return(sender.attempt, rows[-1])
    elif fault:
        with pytest.raises(ValueError, match="^ACK_BINDING$"):
            sender.send(t4, pending)
        assert not sender.attempt.returned
        with pytest.raises(ValueError, match="^ACK_UNCONFIRMED$"):
            box.read()
        rows = kept
    else:
        result = sender.send(t4, pending)
        rows = box.read()
        check_return(result, rows[-1])
    after = slots(db)
    assert _state(db) == before and after[:-1] == prior[:-1]
    assert after[-1][:2] == (n, pending.operation_id) and after[-1][2] is not None
    if len(rows) == n:
        receipt = rows[-1]
        assert rows[:-1] == kept and after[-1][2:] == (
            str(receipt.claim_xid), str(receipt.claim_xid & 0xffffffff))
        m = receipt.message
        cb = source.cut.callbacks[(2, 5, 4, 3)[n - 1] - 1]
        assert (m.n, m.operation_id, m.intake_xid) == (n, pending.operation_id, pending.intake_xids[-1])
        assert (m.callback_id, m.position, m.raw_sha256) == (
            cb.callback_id, cb.position, sha256(cb.raw).hexdigest())
        assert m.execution_id == ("qa-p1", "qa-p2", None, None)[n - 1]
        assert m.verdict == ("BOOKED" if n <= 2 else "STATUS")
    return rows


def _run(db, ctx, vectors, root, stop=None, fault=None):
    connect = factory(db)
    t4, source, qa, _ = _first(db, ctx, vectors, root, ledger_only=False)
    gateway, ref = source.gateway, source.origin.attempt.ref
    view = t4.initialize(db)
    enroll(connect, t4, view.cursor)
    kept = ()
    for n, seq in enumerate((2, 5, 4, 3), 1):
        if n > 1:
            assert Receiver(connect, t4, pending, kept).read() == kept
        callback, = gateway.replay("oms", ref, (seq,))
        assert callback == t4.part_callbacks()[n - 1]
        assert decode(callback.raw, "ExecutionReport")["payload"]["source_sequence"] == str(seq)
        pending = t4.receive(db, view.cursor, callback)
        view = settle(db, t4, pending)
        _observe(connect, t4, view)
        rows = _confirm(db, connect, t4, pending, kept, source, fault if stop == n else None)
        if stop == n:
            assert len(kept) == n - 1 and len(rows) == n - int(fault != "lost")
            assert source.read((source.cut.checkpoint,)) == source.cut
            assert source.cut.checkpoint.revision == (2 if n == 1 else 4)
            return
        kept = rows
        if n == 1:
            assert existing_access(replace(ctx.session, principal="oms", role="RECOVERY", operation="CANCEL"),
                                   "CANCEL", SCOPE)
            assert gateway.cancel("oms", ref) == "CANCEL_PENDING"
            source.inspect(qa, 3, 4)
            t4 = _advance(db, connect, t4, view, source, pending, kept, fault if stop == "r3" else None)
            if stop == "r3":
                return
            p2 = gateway.match("venue", ref, "qa-p2", 6, "10.00")
            source.inspect(qa, 4, 6)
            assert source.cut.callbacks[4] == p2
            t4 = _advance(db, connect, t4, view, source, pending, kept, fault if stop == "r4" else None)
            if stop == "r4":
                return
        if n == 2:
            assert gateway.finish("venue", ref, "CANCELLED") == "FILLED"
            source.inspect(qa, 4, 6)
    assert len({r.claim_xid for r in kept}) == len({r.receipt_id for r in kept}) == 4
    assert len({r.message.operation_id for r in kept}) == len({r.message.callback_id for r in kept}) == 4
    revision = t4.oms_anchor[0] + 4
    snapshot = gateway.query("oms", ref, revision)
    assert snapshot.watermark == 11 and gateway.complete("oms", ref, snapshot, revision)
    source.inspect(qa, 5, 6)
    final = Receiver(connect, t4, pending, kept, source.cut.checkpoint)
    assert final.read() == kept
    with pytest.raises(ValueError, match="^ACK_S24_PHASE$"):
        final.deliver(kept[-1].message)


def test_s24_four_confirmations(db, ctx, vectors, tmp_path):
    _run(db, ctx, vectors, tmp_path / "S24")


@pytest.mark.parametrize("stop,fault", [
    pytest.param("r3", "prefix", id="r3-prefix"),
    pytest.param("r4", "prefix", id="r4-prefix"),
    pytest.param("r3", "missing", id="r3-missing"),
    pytest.param("r4", "send", id="r4-send"),
])
def test_s24_changed_d1_prefix(db, ctx, vectors, tmp_path, stop, fault):
    _run(db, ctx, vectors, tmp_path / "S24", stop, fault)


@pytest.mark.parametrize("stop,fault", [
    pytest.param(1, "raw", id="d1-partial-raw"),
    pytest.param(3, "id", id="d3-partial-id"),
    pytest.param(3, "raw", id="d3-partial-raw"),
    pytest.param(4, "id", id="d4-cancel-id"),
    pytest.param(4, "raw", id="d4-cancel-raw"),
    pytest.param(1, "lost", id="d1-lost"),
    pytest.param(2, "lost", id="d2-lost"),
    pytest.param(3, "lost", id="d3-lost"),
    pytest.param(4, "lost", id="d4-lost"),
])
def test_s24_stop_on_ack(db, ctx, vectors, tmp_path, stop, fault):
    _run(db, ctx, vectors, tmp_path / "S24", stop, fault)
