"""Explicit S01/S02 receiver nodes on the joint tree. One approved empty DB per node."""

import sqlite3
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from multiprocessing import get_context

import pytest

from backend.core.ack import AckSender
from backend.core.ledger import HistoryError
from backend.oms.qa03 import settle
from backend.simulator.consumption import Receiver, enroll
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.core.qa03_ack import factory, financial_rows, slots
from tests.core.qa03_t4 import final_barrier, matched
from tests.risk.conftest import ctx, vectors  # noqa: F401


def _send_and_exit(connect, t4, pending, tip):
    t4 = replace(t4, resolve=q.SESSIONS.get)
    inbox = Receiver(connect, t4, pending, (), tip)
    sender = AckSender(connect, inbox.deliver)
    attempt = sender.send(t4, pending, final_checkpoint=tip)
    assert attempt.returned and attempt.receiver_status == "UNKNOWN"
    # No Attempt, message, receipt or receiver memory travels back to the parent.


def test_read_after_writers_exit(db, ctx, vectors, tmp_path):
    connect = factory(db)
    schema, = db.execute("SELECT current_schema()").fetchone()
    with matched(db, ctx, vectors, tmp_path / "exit", 1) as (t4, view, source, fill):
        enroll(connect, t4, view.cursor)
        pending = t4.receive(db, view.cursor, fill)
        posted = q.read_after_exit(schema, t4, pending)
        tip = final_barrier(db, t4, source, posted)
    before = financial_rows(db)
    child = get_context("spawn").Process(target=_send_and_exit,
                                         args=(connect, replace(t4, resolve=None), pending, tip))
    child.start()
    try:
        child.join(30)
        assert child.exitcode == 0
    finally:
        if child.is_alive():
            child.terminate()
            child.join()
    receipt, = Receiver(connect, t4, pending, (), tip).read()
    ack = receipt.message
    assert ack.n == 1 and ack.verdict == "BOOKED" and ack.binding == pending.binding
    assert ack.operation_id == pending.operation_id == posted.receipts[0]["transaction_id"]
    assert ack.intake_xid == pending.intake_xids[0]
    assert (ack.callback_id, ack.position, ack.raw_sha256) == (
        fill.callback_id, fill.position, sha256(fill.raw).hexdigest())
    assert receipt.claim_xid == int(slots(db)[0][2])
    assert Receiver(connect, t4, pending, (receipt,), tip).read() == (receipt,)
    assert financial_rows(db) == before and q.counts(db) == (1, 1, 0)


def test_distinct_deliveries_and_same_delivery_duplicate(db, ctx, vectors, tmp_path):
    connect = factory(db)
    with matched(db, ctx, vectors, tmp_path / "three", 3) as (t4, view, source, fill):
        enroll(connect, t4, view.cursor)
        kept = ()
        for n in (1, 2, 3):
            callback = fill if n == 1 else source.request("replay", 2)
            pending = t4.receive(db, view.cursor, callback)
            view = settle(db, t4, pending)
            prior = financial_rows(db)
            receiver = Receiver(connect, t4, pending, kept)

            def duplicated(message):
                first = receiver.deliver(message)
                assert receiver.deliver(message) == first
                return first

            attempt = AckSender(connect, duplicated).send(t4, pending)
            assert attempt.returned and attempt.receiver_status == "UNKNOWN"
            checked = Receiver(connect, t4, pending, kept).read()
            assert checked == (*kept, attempt.response)
            assert checked[-1].message == attempt.message
            assert checked[-1].message.operation_id == pending.operation_id
            assert checked[-1].message.n == n
            assert financial_rows(db) == prior and q.counts(db) == (1, 1, 0)
            kept = checked
        assert [r.message.verdict for r in kept] == ["BOOKED", "DUPLICATE", "DUPLICATE"]
        assert len({r.receipt_id for r in kept}) == len({r.message.operation_id for r in kept}) == 3
        assert {r.message.callback_id for r in kept} == {fill.callback_id}
        tip = final_barrier(db, t4, source, view)
    assert Receiver(connect, t4, pending, kept, tip).read() == kept


def test_conflict_keeps_original_receipt(db, ctx, vectors, tmp_path):
    connect = factory(db)
    with matched(db, ctx, vectors, tmp_path / "conflict", 1) as (t4, view, source, fill):
        enroll(connect, t4, view.cursor)
        pending = t4.receive(db, view.cursor, fill)
        settle(db, t4, pending)
        receiver = Receiver(connect, t4, pending, ())
        sent = AckSender(connect, receiver.deliver).send(t4, pending)
        kept = receiver.read()
        prior = financial_rows(db), slots(db)
        with pytest.raises(ValueError, match="^ACK_BINDING$"):
            receiver.deliver(replace(sent.message, operation_id="wrong"))
        assert Receiver(connect, t4, pending, kept).read() == kept == (sent.response,)
        assert (financial_rows(db), slots(db)) == prior


@pytest.mark.parametrize("field", ["scope", "generation", "binding", "ref", "attempt_id",
                                   "reservation_id", "execution_id", "callback_id", "position",
                                   "raw_sha256", "n", "intake_xid", "operation_id", "verdict"])
def test_wrong_binding(db, ctx, vectors, tmp_path, field):
    connect = factory(db)
    with matched(db, ctx, vectors, tmp_path / "binding", 1) as (t4, view, source, fill):
        enroll(connect, t4, view.cursor)
        pending = t4.receive(db, view.cursor, fill)
        settle(db, t4, pending)
        before = financial_rows(db)
        receiver = Receiver(connect, t4, pending, ())

        def changed(message):
            wrong = {"scope": (*message.scope[:-1], "sim2"), "n": True,
                     "position": fill.position + 1, "intake_xid": pending.intake_xids[0] + 1,
                     "verdict": "DUPLICATE"}.get(field, "other")
            return receiver.deliver(replace(message, **{field: wrong}))

        sender = AckSender(connect, changed)
        with pytest.raises(ValueError, match="^ACK_BINDING$"):
            sender.send(t4, pending)
        assert not sender.attempt.returned
        with pytest.raises(ValueError, match="^ACK_UNCONFIRMED$"):
            receiver.read()
        assert financial_rows(db) == before and q.counts(db) == (1, 1, 0)


@pytest.mark.parametrize("case", ["lost", "return-only"])
def test_return_is_not_confirmation(db, ctx, vectors, tmp_path, case):
    connect = factory(db)
    with matched(db, ctx, vectors, tmp_path / "lost", 1) as (t4, view, source, fill):
        enroll(connect, t4, view.cursor)
        pending = t4.receive(db, view.cursor, fill)
        settle(db, t4, pending)
        prior = financial_rows(db)
        receiver = Receiver(connect, t4, pending, ())
        calls = []

        def transport(message):
            calls.append(message)
            if case == "return-only":
                return True
            receiver.deliver(message)
            raise TimeoutError("RETURN_LOST")

        sender = AckSender(connect, transport)
        if case == "lost":
            with pytest.raises(TimeoutError, match="RETURN_LOST"):
                sender.send(t4, pending)
            assert not sender.attempt.returned
        else:
            attempt = sender.send(t4, pending)
            assert attempt.returned and attempt.response is True
        assert sender.attempt.receiver_status == "UNKNOWN"
        with pytest.raises(HistoryError, match="ACK_SLOT_UNAVAILABLE"):
            AckSender(connect, transport).send(t4, pending)
        assert calls == [sender.attempt.message]
    reader = Receiver(connect, t4, pending, ())
    if case == "lost":
        original, = reader.read()
        assert original.message == calls[0]
    else:
        with pytest.raises(ValueError, match="^ACK_UNCONFIRMED$"):
            reader.read()
    assert financial_rows(db) == prior and q.counts(db) == (1, 1, 0)


@pytest.mark.parametrize("fault", ["prior", "head", "row", "slot", "swapped-op"])
def test_second_stops_without_proof(db, ctx, vectors, tmp_path, fault):
    connect = factory(db)
    with matched(db, ctx, vectors, tmp_path / "gap", 3) as (t4, view, source, fill):
        enroll(connect, t4, view.cursor)
        first = t4.receive(db, view.cursor, fill)
        view = settle(db, t4, first)
        original = Receiver(connect, t4, first, ())
        AckSender(connect, original.deliver).send(t4, first)
        kept = original.read()
        second = t4.receive(db, view.cursor, source.request("replay", 2))
        settle(db, t4, second)
        prior = financial_rows(db)
        directory = t4.root / "consumption"
        if fault == "head":
            (directory / "checkpoint.db").rename(tmp_path / "held")
        elif fault == "row":
            with closing(sqlite3.connect(directory / "source.db")) as conn, conn:
                assert conn.execute("DELETE FROM receipts WHERE n=1").rowcount == 1
        elif fault == "slot":
            assert db.execute("UPDATE t4_ack_slot SET claimed_xid=claimed_xid WHERE n=1").rowcount == 1
        receiver = Receiver(connect, t4, second, () if fault == "prior" else kept)

        def deliver(message):
            if fault == "swapped-op":
                message = replace(message, operation_id=first.operation_id)
            return receiver.deliver(message)

        sender = AckSender(connect, deliver)
        reasons = {"prior": "ACK_PREFIX", "row": "ACK_GAP", "slot": "ACK_CLAIM",
                   "swapped-op": "ACK_BINDING"}
        if fault == "head":
            with pytest.raises(sqlite3.Error):
                sender.send(t4, second)
            assert not (directory / "checkpoint.db").exists()
        else:
            with pytest.raises(ValueError, match=f"^{reasons[fault]}$"):
                sender.send(t4, second)
        assert not sender.attempt.returned
        with closing(sqlite3.connect((directory / "source.db").as_uri() + "?mode=ro", uri=True)) as conn:
            assert conn.execute("SELECT n FROM receipts").fetchall() == ([] if fault == "row" else [(1,)])
        assert financial_rows(db) == prior and q.counts(db) == (1, 1, 0)
