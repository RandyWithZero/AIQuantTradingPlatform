"""Explicit S02 ACK boundaries. Each node needs its own approved empty database."""

from dataclasses import replace
from multiprocessing import get_context

import pytest

from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_confirmation import Confirmations
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.core.qa03_ack import financial_rows, slots
from tests.risk.conftest import ctx, vectors  # noqa: F401


@pytest.mark.parametrize("fault,stop", [
    ("return-only", 1), ("return-only", 2), ("lost", 1), ("lost", 2),
    ("wrong-type", 1), ("prior", 2), ("negative", 2), ("both", 1),
], ids=["return-only-D1", "return-only-D2", "lost-D1", "lost-D2",
        "wrong-type", "prior", "negative", "both"])
def test_s02_ack_stops_before_next(db, ctx, vectors, tmp_path, fault, stop):
    schema, = db.execute("SELECT current_schema()").fetchone()
    first = TimeoutError("ACK_RETURN_LOST")
    calls = []
    before = None

    def transport(inbox, message):
        nonlocal before
        calls.append(message)
        if message.n < stop:
            return inbox.deliver(message)
        assert message.n == stop and before is None
        before = financial_rows(db), slots(db)
        if fault == "return-only":
            return True
        if fault == "both":
            raise first
        stored = inbox.deliver(message)
        if fault == "lost":
            raise first
        if fault == "wrong-type":
            return replace(stored, message=replace(message, n=True))
        if fault == "prior":
            return inbox.retained[-1]
        assert fault == "negative"
        return False

    flow = Confirmations(schema, transport)
    if fault in ("lost", "both"):
        error, reason = TimeoutError, "ACK_RETURN_LOST"
    else:
        error = ValueError
        reason = "ACK_UNCONFIRMED" if fault == "return-only" else "ACK_RETURN_MISMATCH"
    with pytest.raises(error) as caught:
        q.run_case("S02", 3, db, ctx, vectors, tmp_path / fault, confirmations=flow)
    # pytest's match includes exception notes. Check the original message separately.
    assert str(caught.value) == reason
    if fault in ("lost", "both"):
        assert caught.value is first
    expected_notes = ["ACK readback unavailable: ValueError"] if fault == "both" else []
    assert getattr(caught.value, "__notes__", []) == expected_notes
    assert [m.n for m in calls] == list(range(1, stop + 1))
    assert len(flow.pending) == len(flow.attempts) == stop and len(flow.kept) == stop - 1
    assert all(a.message is m for a, m in zip(flow.attempts, calls, strict=True))
    last = flow.attempts[-1]
    assert last.receiver_status == "UNKNOWN"
    if fault in ("lost", "both"):
        assert last.returned is False and last.response is None
    else:
        assert last.returned is True
        if fault == "wrong-type":
            assert last.response == flow.observed[-1] and last.response.message.n is True
        elif fault == "prior":
            assert last.response == flow.kept[-1] != flow.observed[-1]
        else:
            assert last.response is (fault == "return-only")
    if fault in ("return-only", "both"):
        assert flow.observed is None
    else:
        assert flow.observed[:-1] == flow.kept and flow.observed[-1].message == last.message
        assert flow.observed[-1].claim_xid == int(before[1][-1][2])

    # The source writer has exited. No extra barrier, send, settlement or release.
    _, fill = flow.t4._source(None)
    assert {m.callback_id for m in calls} == {fill.callback_id}
    assert db.execute("SELECT received,applied FROM t4_control").fetchall() == [(stop, stop)]
    assert [(n, op) for n, op, xid, _ in slots(db) if xid] == [(m.n, m.operation_id) for m in calls]
    assert before == (financial_rows(db), slots(db))
    assert q.counts(db) == (1, 1, 0)


def _write_receipt(inbox, message, pipe):
    with pipe:
        receiver = replace(inbox, t4=replace(inbox.t4, resolve=q.SESSIONS.get))
        pipe.send(receiver.deliver(message))


def _return_after_exit(inbox, message):
    spawn = get_context("spawn")
    reader, writer = spawn.Pipe(duplex=False)
    target = replace(inbox, t4=replace(inbox.t4, resolve=None))
    child = spawn.Process(target=_write_receipt, args=(target, message, writer))
    child.start()
    writer.close()
    try:
        with reader:
            if not reader.poll(30):
                raise TimeoutError("ACK_RETURN_UNKNOWN")
            result = reader.recv()
        child.join(30)
        assert child.exitcode == 0
        return result
    finally:
        if child.is_alive():
            child.terminate()
            child.join()


def test_s02_ack_after_receiver_exit(db, ctx, vectors, tmp_path):
    schema, = db.execute("SELECT current_schema()").fetchone()
    flow = Confirmations(schema, _return_after_exit)
    q.run_case("S02", 3, db, ctx, vectors, tmp_path / "exit", confirmations=flow)
    assert [r.message.verdict for r in flow.kept] == ["BOOKED", "DUPLICATE", "DUPLICATE"]
    assert len({r.message.callback_id for r in flow.kept}) == 1
    assert len({r.claim_xid for r in flow.kept}) == 3
    assert q.counts(db) == (1, 1, 0)


def test_s02_ack_committed_then_return_and_read_lost(db, ctx, vectors, tmp_path, monkeypatch):
    from backend.simulator import consumption
    from tests.acceptance.simulator import qa03_confirmation

    schema, = db.execute("SELECT current_schema()").fetchone()
    root = tmp_path / "lost-after-commit"
    directory, held = root / "consumption", tmp_path / "held-consumption"
    first = TimeoutError("ACK_RETURN_LOST")
    modes, reports, calls = [], [], []
    before = original = None
    transaction = consumption._transaction

    def observe_open(path, mode):
        assert path == directory
        modes.append(mode)
        return transaction(path, mode)

    def observe_report(step, **fields):
        reports.append((step, fields))
        q.emit(step, **fields)

    # Observe the real receipt store and the caller's report without supplying either.
    monkeypatch.setattr(consumption, "_transaction", observe_open)
    monkeypatch.setattr(qa03_confirmation, "emit", observe_report)

    def snapshot(reader):
        assert reader.execute("SELECT received,applied FROM t4_control").fetchall() == [(1, 1)]
        assert q.counts(reader) == (1, 1, 0)
        return financial_rows(reader), slots(reader)

    def transport(inbox, message):
        nonlocal before, original
        calls.append(message)
        assert message.n == 1 and len(calls) == 1
        before = snapshot(db)
        original = inbox.deliver(message)  # Both receipt files are committed and closed.
        directory.rename(held)
        raise first

    flow = Confirmations(schema, transport)
    with pytest.raises(TimeoutError) as caught:
        q.run_case("S02", 3, db, ctx, vectors, root, confirmations=flow)
    assert caught.value is first and str(first) == "ACK_RETURN_LOST"
    assert first.__notes__ == ["ACK readback unavailable: OperationalError"]
    assert modes == ["rwc", "rw", "ro"] and not directory.exists()
    message, = calls
    pending, = flow.pending
    attempt, = flow.attempts
    assert attempt.message is message and attempt.returned is False and attempt.response is None
    assert attempt.receiver_status == "UNKNOWN" and flow.observed is None and flow.kept == ()
    (step, report), = reports
    assert step == "consumption_ack" and report["ordinal"] == 1
    assert report["operation_id"] == pending.operation_id and report["response"] is None
    assert report["attempted"] is True and report["returned"] is False
    assert report["matched"] is False and report["receiver"] == "UNKNOWN"
    assert snapshot(db) == before

    # No final barrier. Restore the original directory, then use only the pre-send cursor.
    held.rename(directory)
    recovered, = consumption.Receiver(flow.connect, flow.t4, pending, ()).read()
    assert modes == ["rwc", "rw", "ro", "ro"]
    assert recovered is not original and recovered.message is not message
    assert recovered == original and qa03_confirmation.same_message(recovered.message, message)
    (n, op, claim, xmin), = before[1]
    assert n == 1 and op == pending.operation_id == recovered.message.operation_id
    assert recovered.claim_xid == int(claim) and int(xmin) == (int(claim) & 0xffffffff)
    assert recovered.message.intake_xid == pending.intake_xids[0]
    assert recovered.message.verdict == "BOOKED"
    with flow.connect() as reader:
        assert reader is not db and snapshot(reader) == before
    assert len(calls) == len(flow.attempts) == 1 and flow.kept == () and flow.observed is None
    q.emit("ack_recovered_read_only", receipt_id=recovered.receipt_id, operation_id=op,
           claim_xid=recovered.claim_xid, continued=False)
