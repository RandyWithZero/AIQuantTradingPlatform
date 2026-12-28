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
