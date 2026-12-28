"""Explicit Core nodes on #67. A fresh, disposable Ops DB per selector."""

import json
from contextlib import ExitStack, contextmanager
from dataclasses import astuple, replace
from functools import partial
from hashlib import sha256
from uuid import uuid4

import pytest

from backend.core.ack import AckSender, _message
from backend.core.ledger import HistoryError
from backend.core.t4 import T4
from backend.risk.model import Keys
from tests.acceptance.simulator import qa03_s11_s12 as cases
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.oms.conftest import connect
from tests.risk.conftest import ctx, vectors  # noqa: F401


@contextmanager
def parts(db, ctx, vectors, root, case, *, ledger_only=True):
    raw = q.INPUT.read_bytes()
    assert sha256(raw).hexdigest() == q.CHECKSUM
    qa = json.loads(raw)
    scenario, = (s for s in qa["scenarios"] if s["id"] == case)
    assert scenario["input"] == "I" and scenario["oracle"] == "filled_parts"
    assert scenario["actions"] == ["submit", *(cases.NAMES[i - 1] for i in cases.ORDER[case])]
    cases.recovery._empty(db, root)
    schema = cases.recovery._database(db)[3]
    intent, ctx = q.project(qa, ctx, vectors)
    plan = q.issue(db, intent, ctx, Keys(*(str(uuid4()) for _ in range(4))))
    with ExitStack() as stack:
        source, ticket = q.dispatch(db, intent, ctx, plan, stack, root)
        cash = qa["initial_state"]["cash"]
        baseline = q.open_book(db, source, ticket, ctx, intent, plan, cash, parts=True)
        anchor, = db.execute("SELECT revision,fingerprint FROM oms_control").fetchall()
        cut = cases._originals(source, ticket, qa)
        report = replace(ctx.session, principal="sim1", role="LOCAL_SIM", operation="REPORT")
        first = "qa-p1" if case == "S11" else "qa-p2"
        t4 = T4(source.origin, plan.binding_hash, report, root, source.config, q.SESSIONS.get,
                cut.checkpoint, cash, first, anchor, parts=case, ledger_only=ledger_only)
        assert t4.part_callbacks() == tuple(cut.callbacks[i - 1] for i in cases.ORDER[case])
        view = t4.initialize(db)
        assert view.account == baseline.account() and q.economics(view.account) == (1000, 0, 100, 0)
        assert not view.postings and not view.receipts and view.posting is None
        yield t4, source, view, schema
        source.finish()
    assert source.read((cut.checkpoint,)) == source.cut


def _slots(db):
    return db.execute("""SELECT n,operation_id,claimed_xid::text,s.xmin::text,r.xmin::text
                         FROM t4_ack_slot s JOIN t4_receipt r USING(n) ORDER BY n""").fetchall()


def _advance(db, source, t4, before, schema):
    n = before.cursor.received + 1
    seq = cases.ORDER[t4.parts][n - 1]
    code = cases.RESULTS[t4.parts][n - 1]
    callback = source.request("replay_part", seq)
    pending = t4.receive(db, before.cursor, callback)
    with connect(schema) as reader:
        intake = t4.observe(reader, pending)
        assert intake.account == before.account and intake.postings == before.postings
        assert intake.receipts == before.receipts and intake.posting is None
    with db.transaction():
        staged = t4.settle(db, pending)
    with connect(schema) as reader:
        view = t4.observe(reader, replace(pending, applied=n))
        assert view == staged and view.receipts[:-1] == before.receipts
        audit = view.receipts[-1]
        assert audit["result"] == code and audit["source_sequence"] == str(seq)
        assert audit["before"] == before.account and audit["after"] == view.account
        assert audit["callback_id"] == callback.callback_id
        assert audit["transaction_id"] == pending.operation_id
        assert len({r["transaction_id"] for r in view.receipts}) == n
        assert reader.execute("SELECT n,callback,source_position,raw FROM t4_inbox ORDER BY n").fetchall() == [
            (i, cb.callback_id, cb.position, cb.raw)
            for i, cb in enumerate(t4.part_callbacks()[:n], 1)]
        slots = _slots(reader)
        assert len(slots) == n
        for i, op, claim, owner, receipt in slots:
            assert op == view.receipts[i - 1]["transaction_id"] and claim is None and owner == receipt
        assert reader.execute("SELECT * FROM t4_batch ORDER BY n").fetchall() == [
            astuple(p) for p in view.postings]
        local = q.committed(reader, t4.origin.attempt)
        assert local.state["reserved"] == 10000 and local.state["status"] == "OPEN"
        assert "qa03_spend" not in local.facts and "release" not in local.facts
    qty = (4 if t4.parts == "S11" else 6) if n <= 2 else 10
    assert q.economics(view.account) == (1000 - qty * 10, qty, 100 - qty * 10, 1 if n <= 2 else 2)
    assert view.account["status"] == ("PARTIAL" if n <= 2 else "FILLED")
    key = {2: "qa-p1", 4: "qa-p2"}.get(seq)
    if code == "BOOKED":
        p = view.posting
        assert p.n == n and p.execution_id == key and p.transaction_id == pending.operation_id
        assert p.attempt_id == t4.origin.attempt.attempt_id
        assert p.reservation_id == t4.origin.attempt.reservation_id
        assert p.shares == (4 if seq == 2 else 6)
        assert p.debit_cents == p.credit_cents == p.consumed_cents == p.shares * 1000
        assert view.postings == (*before.postings, p)
    else:
        assert view.posting is None and view.postings == before.postings and audit["batch"] is None
        assert view.account == before.account
    # Check serialization inputs only. No delivery, mock receiver or inferred confirmation.
    message = _message(t4, pending, t4.part_callbacks()[n - 1], audit)
    assert (message.n, message.operation_id, message.intake_xid, message.verdict) == (
        n, pending.operation_id, pending.intake_xids[-1], code)
    assert (message.execution_id, message.callback_id, message.position, message.raw_sha256) == (
        key, callback.callback_id, callback.position, sha256(callback.raw).hexdigest())
    sender = AckSender(partial(connect, schema), pytest.fail)
    with pytest.raises(HistoryError, match="^ACK_LEDGER_ONLY$"):
        sender.send(t4, pending)
    assert sender.attempt is None and _slots(db) == slots
    return view


@pytest.mark.parametrize("case", ["S11", "S12"])
def test_five_persistent_deliveries(db, ctx, vectors, tmp_path, case):
    with parts(db, ctx, vectors, tmp_path / case, case) as (t4, source, view, schema):
        for _ in range(5):
            view = _advance(db, source, t4, view, schema)
        assert [p.n for p in view.postings] == [1, 3]
        assert {p.execution_id for p in view.postings} == {"qa-p1", "qa-p2"}
        assert sum(p.consumed_cents for p in view.postings) == 10000
        with pytest.raises(HistoryError, match="^T4_PART_SEQUENCE$"):
            t4.receive(db, view.cursor, source.cut.callbacks[1])
        streams = cases._terminal(source, source.cut, t4.oms_anchor[0])
        tip = source.cut.checkpoint
    with connect(schema) as reader:
        restored = t4.observe(reader, view.cursor, final_checkpoint=tip)
        assert restored == view and len(_slots(reader)) == 5
        assert streams["balances"] == [["USD", restored.account["cash"]["USD"]]]
        assert streams["positions"] == [["SYNTH", int(restored.account["position"]["qty"])]]


@pytest.mark.parametrize("n", [3, 5])
def test_position_eight_mismatch(db, ctx, vectors, tmp_path, n):
    with parts(db, ctx, vectors, tmp_path / "S12", "S12") as (t4, source, view, schema):
        for _ in range(n - 1):
            view = _advance(db, source, t4, view, schema)
        wrong = source.request("replay_part", 3 if n == 3 else 2)
        assert wrong.position == t4.part_callbacks()[n - 1].position == 8
        with pytest.raises(HistoryError, match="^T4_CALLBACK$"):
            t4.receive(db, view.cursor, wrong)
        assert t4.observe(db, view.cursor) == view and len(_slots(db)) == n - 1


@pytest.mark.parametrize("fault,reason", [
    pytest.param("slot", "T4_PART_SLOT", id="slot"),
    pytest.param("batch", "T4_BATCH_TRANSACTION", id="batch"),
    pytest.param("mode", "T4_CURSOR", id="mode"),
])
def test_prefix_lost_before_d3(db, ctx, vectors, tmp_path, fault, reason):
    with parts(db, ctx, vectors, tmp_path / "S11", "S11") as (t4, source, view, schema):
        for _ in range(2):
            view = _advance(db, source, t4, view, schema)
        if fault == "slot":
            assert db.execute("DELETE FROM t4_ack_slot WHERE n=2").rowcount == 1
        elif fault == "batch":
            assert db.execute("UPDATE t4_batch SET shares=shares WHERE n=1").rowcount == 1
        else:
            t4 = replace(t4, ledger_only=False)
        cb = source.request("replay_part", 4)
        with pytest.raises(HistoryError, match=f"^{reason}$"):
            t4.receive(db, view.cursor, cb)
        with connect(schema) as reader:
            with pytest.raises(HistoryError, match=f"^{reason}$"):
                t4.observe(reader, view.cursor)
            assert reader.execute("SELECT received,applied FROM t4_control").fetchall() == [(2, 2)]
            assert reader.execute("SELECT n FROM t4_batch").fetchall() == [(1,)]
            assert q.committed(reader, t4.origin.attempt).state["reserved"] == 10000


def test_joint_missing_spend_stops_ack(db, ctx, vectors, tmp_path):
    with parts(db, ctx, vectors, tmp_path / "S12", "S12", ledger_only=False) as (t4, source, view, schema):
        pending = t4.receive(db, view.cursor, source.request("replay_part", 4))
        # A broken caller committed only Core. Never retrofit the missing OMS work.
        with db.transaction():
            t4.settle(db, pending)
        sender = AckSender(partial(connect, schema), pytest.fail)
        with pytest.raises(HistoryError, match="^T4_PART_REVISION$"):
            sender.send(t4, pending)
        assert sender.attempt is None and _slots(db)[0][2] is None
        with pytest.raises(HistoryError, match="^T4_PART_REVISION$"):
            t4.receive(db, replace(pending, applied=1), source.cut.callbacks[0])
        assert db.execute("SELECT received,applied FROM t4_control").fetchall() == [(1, 1)]
        assert q.committed(db, t4.origin.attempt).state["reserved"] == 10000


def test_second_batch_requires_original_operation(db, ctx, vectors, tmp_path):
    with parts(db, ctx, vectors, tmp_path / "S12", "S12") as (t4, source, view, schema):
        for _ in range(2):
            view = _advance(db, source, t4, view, schema)
        slots = _slots(db)
        pending = t4.receive(db, view.cursor, source.request("replay_part", 2))
        with pytest.raises(HistoryError, match="^T4_OPERATION$"):
            with db.transaction():
                t4.settle(db, replace(pending, operation_id=view.cursor.operation_id))
        with connect(schema) as reader:
            held = t4.observe(reader, pending)
            assert held.cursor.received == 3 and held.cursor.applied == 2
            assert held.receipts == view.receipts and _slots(reader) == slots
            assert held.postings == view.postings and held.posting is None
            assert q.economics(held.account) == (940, 6, 40, 1)
