"""Explicit joint QA-03 nodes. One fresh Ops database per selected node."""

from dataclasses import replace
from functools import partial
from hashlib import sha256
from multiprocessing import get_context

import pytest
from psycopg.errors import LockNotAvailable

from backend.core.ack import AckSender, ConsumptionAck
from backend.core.ledger import HistoryError
from backend.oms.qa03 import settle
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.core.qa03_t4 import final_barrier, matched, settle as core_only
from tests.oms.conftest import connect
from tests.risk.conftest import ctx, vectors  # noqa: F401


def factory(db):
    schema, = db.execute("SELECT current_schema()").fetchone()
    return partial(connect, schema)


def financial_rows(db):
    return q.durable_rows(db), db.execute("SELECT xmin::text,* FROM oms_control").fetchall()


def slots(db):
    return db.execute("""SELECT n, operation_id, claimed_xid::text, xmin::text
                         FROM t4_ack_slot ORDER BY n""").fetchall()


def refuse(db, t4, mark, reason, *, tip=None):
    before = financial_rows(db), slots(db)
    calls = []
    sender = AckSender(factory(db), calls.append)
    with pytest.raises(HistoryError, match=f"^{reason}$"):
        sender.send(t4, mark, final_checkpoint=tip)
    assert sender.attempt is None and not calls
    assert (financial_rows(db), slots(db)) == before


def test_h6_send_after_writer_exit(db, ctx, vectors, tmp_path):
    schema, = db.execute("SELECT current_schema()").fetchone()
    with matched(db, ctx, vectors, tmp_path / "exit", 1) as (t4, before, source, fill):
        pending = t4.receive(db, before.cursor, fill)
        posted = q.read_after_exit(schema, t4, pending)
        tip = final_barrier(db, t4, source, posted)
    # Neither the T4 writer nor the gateway is available to answer the sender.
    assert pending.operation_id == posted.receipts[0]["transaction_id"]
    before = financial_rows(db)
    reader, writer = get_context("spawn").Pipe(duplex=False)
    with reader, writer:
        sender = AckSender(factory(db), writer.send)
        attempt = sender.send(t4, pending, final_checkpoint=tip)
        assert reader.poll(1) and reader.recv() == attempt.message
        assert not reader.poll()
    t = t4.origin.attempt
    assert attempt.message == ConsumptionAck(
        t.scope, t4.origin.generation, pending.binding, t.ref, t.attempt_id, t.reservation_id,
        "qa-e1", fill.callback_id, fill.position, sha256(fill.raw).hexdigest(),
        1, pending.intake_xids[0], pending.operation_id, "BOOKED")
    assert attempt is sender.attempt and attempt.returned and attempt.response is None
    assert attempt.receiver_status == "UNKNOWN"
    assert financial_rows(db) == before and q.counts(db) == (1, 1, 0)
    refuse(db, t4, pending, "ACK_SLOT_UNAVAILABLE", tip=tip)


@pytest.mark.parametrize("target", ["D2", "D3", "stale", "wrong-op"])
def test_duplicate_operation(db, ctx, vectors, tmp_path, target):
    with matched(db, ctx, vectors, tmp_path / "dup", 3) as (t4, view, source, fill):
        marks = []
        for n in range(1, 3 if target == "D2" else 4):
            delivery = fill if n == 1 else source.request("replay", 2)
            mark = t4.receive(db, view.cursor, delivery)
            marks.append(mark)
            view = settle(db, t4, mark)
            assert mark.operation_id == view.receipts[-1]["transaction_id"]
        assert len({m.operation_id for m in marks}) == len(marks)
        assert q.counts(db) == (1, 1, 0)
        if target == "stale":
            refuse(db, t4, marks[0], "T4_CURSOR")
            return
        if target == "wrong-op":
            refuse(db, t4, replace(mark, operation_id=marks[0].operation_id), "T4_OPERATION")
            return
        prior = financial_rows(db)
        calls = []
        reply = {"accepted": True}

        def receive(message):
            calls.append(message)
            with pytest.raises(LockNotAvailable):
                with db.transaction():
                    db.execute("LOCK TABLE t4_receipt IN ROW EXCLUSIVE MODE NOWAIT")
            return reply

        result = AckSender(factory(db), receive).send(t4, mark)
        assert result.returned and result.response is reply and result.receiver_status == "UNKNOWN"
        assert calls == [result.message] and result.message.n == len(marks)
        assert result.message.operation_id == marks[-1].operation_id
        assert result.message.verdict == "DUPLICATE" and view.receipts[-1]["batch"] is None
        assert [row[0] for row in slots(db) if row[2] is not None] == [len(marks)]
        assert financial_rows(db) == prior and q.counts(db) == (1, 1, 0)


@pytest.mark.parametrize("outcome", ["negative", "lost"])
def test_no_retry(db, ctx, vectors, tmp_path, outcome):
    with matched(db, ctx, vectors, tmp_path / "once", 1) as (t4, view, source, fill):
        pending = t4.receive(db, view.cursor, fill)
        settle(db, t4, pending)
        prior = financial_rows(db)
        calls = []

        def receive(message):
            calls.append(message)
            if outcome == "lost":
                raise TimeoutError("NO_RESPONSE")
            return False

        sender = AckSender(factory(db), receive)
        if outcome == "lost":
            with pytest.raises(TimeoutError, match="NO_RESPONSE"):
                sender.send(t4, pending)
            assert not sender.attempt.returned
        else:
            result = sender.send(t4, pending)
            assert result.returned and result.response is False
        assert sender.attempt.receiver_status == "UNKNOWN"
        with pytest.raises(HistoryError, match="ACK_ALREADY_REQUESTED"):
            sender.send(t4, pending)
        refuse(db, t4, pending, "ACK_SLOT_UNAVAILABLE")
        assert calls == [sender.attempt.message]
        assert financial_rows(db) == prior and q.counts(db) == (1, 1, 0)


@pytest.mark.parametrize("fault", ["pending", "core", "op", "history", "rewrite", "slot"])
def test_missing_evidence(db, ctx, vectors, tmp_path, fault):
    with matched(db, ctx, vectors, tmp_path / "stop", 1) as (t4, view, source, fill):
        pending = t4.receive(db, view.cursor, fill)
        if fault == "pending":
            refuse(db, t4, pending, "T4_CURSOR")
            assert not slots(db) and q.counts(db) == (0, 0, 0)
        elif fault == "core":
            core_only(db, t4, pending)
            refuse(db, t4, pending, "OMS_SPEND_MISMATCH")
            assert q.counts(db) == (1, 0, 0)
        else:
            settle(db, t4, pending)
            if fault == "op":
                refuse(db, t4, replace(pending, operation_id=None), "ACK_HANDOFF")
            elif fault == "history":
                assert db.execute("DELETE FROM oms_audit WHERE action='T2'").rowcount == 1
                refuse(db, t4, pending, "HISTORY_DAMAGED")
            elif fault == "rewrite":
                assert db.execute("UPDATE t4_inbox SET raw=raw").rowcount == 1
                refuse(db, t4, pending, "T4_INTAKE_TRANSACTION")
            else:
                assert db.execute("UPDATE t4_ack_slot SET claimed_xid=NULL").rowcount == 1
                refuse(db, t4, pending, "ACK_SLOT_UNAVAILABLE")
            assert q.counts(db) == (1, 1, 0)


def test_access_lost_after_claim(db, ctx, vectors, tmp_path):
    with matched(db, ctx, vectors, tmp_path / "access", 1) as (t4, view, source, fill):
        pending = t4.receive(db, view.cursor, fill)
        settle(db, t4, pending)
        prior = financial_rows(db)
        calls = []

        def resolve(session):
            if slots(db)[0][2] is not None:
                return None
            return q.SESSIONS.get(session)

        sender = AckSender(factory(db), calls.append)
        with pytest.raises(PermissionError, match="FORBIDDEN"):
            sender.send(replace(t4, resolve=resolve), pending)
        assert sender.attempt is None and not calls and slots(db)[0][2] is not None
        refuse(db, t4, pending, "ACK_SLOT_UNAVAILABLE")
        assert financial_rows(db) == prior and q.counts(db) == (1, 1, 0)
