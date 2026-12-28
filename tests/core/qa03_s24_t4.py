"""Explicit S24 selectors on the #92 joint tree. One approved fresh lab per node."""

import json
from dataclasses import astuple, replace
from functools import partial
from hashlib import sha256
from uuid import uuid4

import pytest

from backend.core.ack import AckSender, _message
from backend.core.contracts import SCOPE, SOURCE
from backend.core.ledger import HistoryError
from backend.core.t4 import T4
from backend.oms import store
from backend.risk.dispatch import existing_access
from backend.risk.model import Keys
from tests.acceptance.simulator import qa03_s24 as scenario
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.core.qa03_parts import _slots
from tests.oms.conftest import connect
from tests.risk.conftest import ctx, vectors  # noqa: F401


def _first(db, ctx, vectors, root, *, ledger_only=True):
    data = q.INPUT.read_bytes()
    assert sha256(data).hexdigest() == q.CHECKSUM
    qa = json.loads(data)
    case, = (s for s in qa["scenarios"] if s["id"] == "S24")
    assert case == dict(id="S24", input="I", oracle="filled_parts", actions=[
        "submit", "P1", "request_cancel", "P2", "late_cancel_status", "late_partial_status"])
    database = scenario.recovery._database(db)
    scenario.recovery._empty(db, root)
    raw, ctx = q.project(qa, ctx, vectors)
    plan = q.issue(db, raw, ctx, Keys(*(str(uuid4()) for _ in range(4))))
    attempt = q.claim(db, raw, ctx, plan)
    with store.locked(db, "CALL") as tx:
        source = scenario.Source(root, *q.submission(tx, ctx, raw, plan, attempt))
        ticket = source.origin.attempt
        source.gateway.preflight(ticket.owner, ticket)
        q.check(tx, "H3", ctx, raw, plan, attempt)
        accepted = source.gateway.submit(ticket.owner, ticket)
        source.inspect(qa, 1, 1)
        assert accepted == source.cut.outcome
        tx.add("mapping", dict(ref=ticket.ref, order=accepted.order_id, position=accepted.position,
                               ack=accepted.response.raw.decode(), callback=accepted.response.callback_id))
        tx.state["status"] = "OPEN"
    cash = qa["initial_state"]["cash"]
    baseline = q.open_book(db, source, ticket, ctx, raw, plan, cash, parts=True)
    assert q.economics(baseline.account()) == (1000, 0, 100, 0)
    anchor, = db.execute("SELECT revision,fingerprint FROM oms_control").fetchall()
    report = replace(ctx.session, role=SOURCE, principal="sim1", operation="REPORT")
    p1 = source.gateway.match("venue", ticket.ref, "qa-p1", 4, "10.00")
    source.inspect(qa, 2, 3)
    assert source.cut.callbacks[1] == p1
    t4 = T4(source.origin, plan.binding_hash, report, root, source.config, scenario.SESSIONS.get,
            source.cut.checkpoint, cash, "qa-p1", anchor, parts="S24", ledger_only=ledger_only,
            s24_callbacks=source.cut.callbacks)
    return t4, source, qa, database


def _observe(database, t4, cursor, tip=None):
    with connect(database[3]) as reader:
        assert scenario.recovery._database(reader) == database
        view = t4.observe(reader, cursor, final_checkpoint=tip)
        assert reader.execute("SELECT * FROM t4_batch ORDER BY n").fetchall() == [
            astuple(p) for p in view.postings]
        slots = _slots(reader)
        assert len(slots) == len(view.receipts)
        for n, op, claim, owner, receipt in slots:
            assert op == view.receipts[n - 1]["transaction_id"] and claim is None and owner == receipt
        assert reader.execute("SELECT rev,tip FROM t4_s24_cut ORDER BY rev").fetchall() == [
            (p.revision, p.tip) for p in (t4.checkpoint, *t4.s24_extensions)]
        local = q.committed(reader, t4.origin.attempt)
        assert local.state["reserved"] == 10000 and local.state["status"] == "OPEN"
        assert "qa03_spend" not in local.facts and "release" not in local.facts
        return view


def _deliver(db, database, t4, view, cb):
    n = view.cursor.received + 1
    seq = (2, 5, 4, 3)[n - 1]
    execution = ("qa-p1", "qa-p2", None, None)[n - 1]
    assert t4.part_callbacks()[n - 1] == cb
    pending = t4.receive(db, view.cursor, cb)
    intake = _observe(database, t4, pending)
    assert intake.account == view.account and intake.postings == view.postings
    assert intake.receipts == view.receipts and intake.posting is None
    with db.transaction():
        staged = t4.settle(db, pending)
    current = _observe(database, t4, replace(pending, applied=n))
    assert current == staged and current.receipts[:-1] == view.receipts
    audit = current.receipts[-1]
    assert audit["before"] == view.account and audit["after"] == current.account
    assert audit["source_sequence"] == str(seq) and audit["callback_id"] == cb.callback_id
    assert audit["result"] == ("BOOKED" if n <= 2 else "STATUS")
    assert audit["transaction_id"] == pending.operation_id and audit["execution_id"] == execution
    if n <= 2:
        p = current.posting
        assert current.postings == (*view.postings, p)
        assert (p.n, p.execution_id, p.transaction_id) == (n, execution, pending.operation_id)
        assert p.shares == (4 if n == 1 else 6)
        assert p.consumed_cents == p.credit_cents == p.debit_cents == 1000 * p.shares
    else:
        assert current.account == view.account and current.postings == view.postings
        assert current.posting is None and audit["batch"] is None
    assert q.economics(current.account) == ((960, 4, 60, 1) if n == 1 else (900, 10, 0, 2))
    assert current.account["status"] == ("PARTIAL" if n == 1 else "FILLED")
    msg = _message(t4, pending, cb, audit)
    assert (msg.n, msg.operation_id, msg.intake_xid, msg.verdict) == (
        n, pending.operation_id, pending.intake_xids[-1], audit["result"])
    assert (msg.callback_id, msg.raw_sha256, msg.position, msg.execution_id) == (
        cb.callback_id, sha256(cb.raw).hexdigest(), cb.position, execution)
    sender = AckSender(partial(connect, database[3]), pytest.fail)
    with pytest.raises(HistoryError, match="^ACK_LEDGER_ONLY$"):
        sender.send(t4, pending)
    assert sender.attempt is None
    return current


def _cancel(db, ctx, t4, source, qa, database):
    initial = t4.initialize(db)
    assert _observe(database, t4, initial.cursor) == initial
    assert t4.part_callbacks() == (source.cut.callbacks[1],)
    first = _deliver(db, database, t4, initial, source.cut.callbacks[1])
    source.inspect(qa, 2, 3)
    assert existing_access(replace(ctx.session, principal="oms", role="RECOVERY", operation="CANCEL"),
                           "CANCEL", SCOPE)
    assert source.gateway.cancel("oms", t4.origin.attempt.ref) == "CANCEL_PENDING"
    source.inspect(qa, 3, 4)
    held = t4.advance_s24(db, first.cursor, source.cut.checkpoint)
    assert _observe(database, held, first.cursor) == first
    assert held.part_callbacks() == (source.cut.callbacks[1],)
    return held, first


def test_s24_four_persistent_deliveries(db, ctx, vectors, tmp_path):
    t4, source, qa, database = _first(db, ctx, vectors, tmp_path / "S24")
    held, first = _cancel(db, ctx, t4, source, qa, database)
    gateway, ref = source.gateway, source.origin.attempt.ref
    p2 = gateway.match("venue", ref, "qa-p2", 6, "10.00")
    source.inspect(qa, 4, 6)
    full = held.advance_s24(db, first.cursor, source.cut.checkpoint)
    assert _observe(database, full, first.cursor) == first
    view = _deliver(db, database, full, first, p2)
    assert gateway.finish("venue", ref, "CANCELLED") == "FILLED"
    for seq in (4, 3):
        late, = gateway.replay("oms", ref, (seq,))
        view = _deliver(db, database, full, view, late)
    assert len(view.receipts) == 4 and len(view.postings) == 2
    assert len({r["transaction_id"] for r in view.receipts}) == 4
    with pytest.raises(HistoryError, match="^T4_PART_SEQUENCE$"):
        full.receive(db, view.cursor, p2)
    snapshot = gateway.query("oms", ref, t4.oms_anchor[0])
    assert gateway.complete("oms", ref, snapshot, t4.oms_anchor[0]) is True
    streams = source.inspect(qa, 5, 6)
    assert streams["balances"] == [["USD", view.account["cash"]["USD"]]]
    assert streams["positions"] == [["SYNTH", int(view.account["position"]["qty"])]]
    assert _observe(database, full, view.cursor, source.cut.checkpoint) == view


@pytest.mark.parametrize("fault,reason", [
    ("missing", "T4_PART_PLAN"), ("swapped", "T4_S24_PREFIX"), ("raw", "T4_S24_PREFIX"),
], ids=["missing", "swapped", "raw"])
def test_s24_original_three(db, ctx, vectors, tmp_path, fault, reason):
    t4, source, _, _ = _first(db, ctx, vectors, tmp_path / "S24")
    ack, p1, partial_status = source.cut.callbacks
    altered = {"missing": (ack, p1), "swapped": (ack, partial_status, p1),
               "raw": (ack, p1, replace(partial_status, raw=p1.raw))}
    with pytest.raises(HistoryError, match=f"^{reason}$"):
        replace(t4, s24_callbacks=altered[fault]).initialize(db)
    assert db.execute("SELECT to_regclass('t4_control'),to_regclass('t4_s24_cut')").fetchall() == [(None, None)]
    assert q.committed(db, source.origin.attempt).state["reserved"] == 10000


@pytest.mark.parametrize("fault,reason", [
    ("old", "T4_S24_TIP"), ("early", "T4_PART_SEQUENCE"),
    ("regressed", "T4_S24_CHECKPOINT"), ("missing", "T4_S24_CHECKPOINT"),
    ("repeat", "T4_S24_HISTORY"),
], ids=["old", "early", "regressed", "missing", "repeat"])
def test_s24_held_prefix(db, ctx, vectors, tmp_path, fault, reason):
    t4, source, qa, database = _first(db, ctx, vectors, tmp_path / "S24")
    held, first = _cancel(db, ctx, t4, source, qa, database)
    with pytest.raises(HistoryError, match=f"^{reason}$"):
        if fault in ("old", "early"):
            current = t4 if fault == "old" else held
            current.receive(db, first.cursor, source.cut.callbacks[3])
        elif fault == "repeat":
            t4.advance_s24(db, first.cursor, source.cut.checkpoint)
        else:
            held.advance_s24(db, first.cursor, t4.checkpoint if fault == "regressed" else None)
    assert _observe(database, held, first.cursor) == first


@pytest.mark.parametrize("fault,reason", [
    ("skip", "T4_S24_CHECKPOINT"), ("replaced", "T4_S24_PREFIX"), ("same-position", "T4_CALLBACK"),
], ids=["skip", "replaced", "same-position"])
def test_s24_extension_stop(db, ctx, vectors, tmp_path, fault, reason):
    t4, source, qa, database = _first(db, ctx, vectors, tmp_path / "S24")
    held, first = _cancel(db, ctx, t4, source, qa, database)
    source.gateway.match("venue", source.origin.attempt.ref, "qa-p2", 6, "10.00")
    source.inspect(qa, 4, 6)
    tip = source.cut.checkpoint
    if fault == "same-position":
        full = held.advance_s24(db, first.cursor, tip)
        second = _deliver(db, database, full, first, source.cut.callbacks[4])
        with pytest.raises(HistoryError, match=f"^{reason}$"):
            full.receive(db, second.cursor, source.cut.callbacks[2])
        assert _observe(database, full, second.cursor) == second
        return
    changed = replace(held.s24_extensions[0], tip=t4.checkpoint.tip)
    stale = t4 if fault == "skip" else replace(held, s24_extensions=(changed,))
    with pytest.raises(HistoryError, match=f"^{reason}$"):
        stale.advance_s24(db, first.cursor, tip)
    with connect(database[3]) as reader:
        assert reader.execute("SELECT received,applied FROM t4_control").fetchall() == [(1, 1)]
        assert reader.execute("SELECT * FROM t4_batch").fetchall() == [astuple(first.posting)]
        assert reader.execute("SELECT rev FROM t4_s24_cut ORDER BY rev").fetchall() == [(2,), (3,)]
        assert len(_slots(reader)) == 1 and _slots(reader)[0][2] is None


def test_s24_lost_original_before_settle(db, ctx, vectors, tmp_path):
    t4, source, _, database = _first(db, ctx, vectors, tmp_path / "S24")
    initial = t4.initialize(db)
    pending = t4.receive(db, initial.cursor, source.cut.callbacks[1])
    changed = replace(t4, s24_callbacks=(source.cut.callbacks[0],) * 3)
    with pytest.raises(HistoryError, match="^T4_S24_PREFIX$"):
        with db.transaction():
            changed.settle(db, pending)
    held = _observe(database, t4, pending)
    assert held.account == initial.account and not held.receipts and not held.postings
    assert (held.cursor.received, held.cursor.applied) == (1, 0)


def test_s24_no_ack_without_oms_spend(db, ctx, vectors, tmp_path):
    t4, source, _, database = _first(db, ctx, vectors, tmp_path / "S24", ledger_only=False)
    initial = t4.initialize(db)
    pending = t4.receive(db, initial.cursor, source.cut.callbacks[1])
    # Negative control only. Model a caller that failed to join the OMS write.
    with db.transaction():
        t4.settle(db, pending)
    sender = AckSender(partial(connect, database[3]), pytest.fail)
    with pytest.raises(HistoryError, match="^T4_PART_REVISION$"):
        sender.send(t4, pending)
    assert sender.attempt is None and _slots(db)[0][2] is None
    assert q.committed(db, source.origin.attempt).state["reserved"] == 10000
    assert db.execute("SELECT n,execution_id FROM t4_batch").fetchall() == [(1, "qa-p1")]
    assert source.read((t4.checkpoint,)) == source.cut
