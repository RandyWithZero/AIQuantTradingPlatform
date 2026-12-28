"""Fixed S11/S12 durable plans. Each node requires a fresh approved Ops database."""

import json
from dataclasses import asdict, replace
from hashlib import sha256

import pytest
from psycopg.errors import CheckViolation

from backend.core.ledger import HistoryError
from backend.oms.qa03 import observe, settle
from backend.simulator.source import _transaction
from tests.acceptance.simulator import qa03_s05 as recovery
from tests.acceptance.simulator import qa03_s11_s12 as parts
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_confirmation import Confirmations
from tests.acceptance.simulator.qa03_consumption_ack import _return_after_exit
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.core.qa03_ack import financial_rows, slots
from tests.core.qa03_parts import parts as mapped_parts
from tests.oms.conftest import connect
from tests.risk.conftest import ctx, vectors  # noqa: F401


def _economic_rows(db):
    return db.execute("""
        SELECT b.n,b.execution_id,b.shares,b.consumed_cents,b.transaction_id,
               b.xmin::text,s.xmin::text,r.xmin::text,a.xmin::text,s.body
        FROM t4_batch b JOIN oms_fact s ON s.kind='qa03_spend' AND s.identity=b.execution_id
        JOIN t4_receipt r ON r.n=b.n
        JOIN oms_audit a ON a.action='T4' AND a.result='BOOKED' AND a.xmin=r.xmin
        ORDER BY b.n
    """).fetchall()


def _inspect(flow, cursor, database, prior, *, tip=None, open_reader=connect):
    with open_reader(flow.schema) as reader:
        assert recovery._database(reader) == database
        view = observe(reader, flow.t4, cursor, final_checkpoint=tip)
        local = q.committed(reader, flow.t4.origin.attempt)
        n = cursor.applied
        assert local.revision == prior.revision + n
        assert q.wire({k: v for k, v in local.facts.items() if k != "qa03_spend"}) == q.wire(prior.facts)
        qty = (4 if flow.t4.parts == "S11" else 6) if n < 3 else 10
        batches = 1 if n < 3 else 2
        if not n:
            qty = batches = 0
        status = "FILLED" if n >= 3 else ("PARTIAL" if n else "OPEN")
        assert local.state == dict(prior.state, status=status, reserved=10000 - 1000 * qty)
        assert q.economics(view.account) == (1000 - 10 * qty, qty, 100 - 10 * qty, batches)
        assert view.account["status"] == (status if n else "ACCEPTED")
        assert q.counts(reader) == (batches, batches, 0)
        rows = _economic_rows(reader)
        assert [r[0] for r in rows] == [1, 3][:batches]
        for row, posting in zip(rows, view.postings, strict=True):
            ordinal = row[0]
            seq = parts.ORDER[flow.t4.parts][ordinal - 1]
            key, shares = ("qa-p1", 4) if seq == 2 else ("qa-p2", 6)
            assert row[1:5] == (key, shares, shares * 1000, flow.pending[ordinal - 1].operation_id)
            assert len(set(row[5:9])) == 1 and row[9] == asdict(posting)
        return view, rows


def _receiver_files(flow):
    with _transaction(flow.t4.root / "consumption", "ro") as reader:
        rows = reader.execute("SELECT n,operation,receipt_id,claim,body FROM receipts ORDER BY n").fetchall()
        head, = reader.execute("SELECT binding,n,tip FROM guard.head").fetchall()
    return rows, head


def _original_prefix(flow, size):
    assert len(flow.kept) == size
    rows, head = _receiver_files(flow)
    assert rows == [(n, r.message.operation_id, r.receipt_id, str(r.claim_xid), q.wire(asdict(r.message)))
                    for n, r in enumerate(flow.kept, 1)]
    tip = sha256(q.wire([asdict(r) for r in flow.kept])).hexdigest()
    assert head == (flow.pending[0].binding, size, tip)
    return rows, head


def _lose_last(flow, first, reason):
    # Only after both real return/readback pairs have been accepted.
    flow.require_prefix(2)
    rows, head = _original_prefix(flow, 2)
    first_rows, first_head = first
    assert rows[:1] == first_rows and first_head[0] == head[0]
    with _transaction(flow.t4.root / "consumption", "rw") as writer:
        deleted = writer.execute("DELETE FROM receipts WHERE n=2 AND receipt_id=?", (rows[1][2],))
        assert deleted.rowcount == 1
        if reason == "ACK_PREFIX":
            changed = writer.execute("UPDATE guard.head SET n=?,tip=? WHERE binding=? AND n=? AND tip=?",
                                     (*first_head[1:], *head))
            assert changed.rowcount == 1
    expected = (first_rows, first_head if reason == "ACK_PREFIX" else head)
    assert _receiver_files(flow) == expected
    return expected


def _deliver(db, flow, source, cut, database, prior, view, *, rollback=None, loss=None):
    case = flow.t4.parts
    physical = []
    calls = []

    def request_and_receive(cursor, sequence):
        calls.append(("replay", sequence))
        callback = source.request("replay_part", sequence)
        assert source.cut == cut and callback == cut.callbacks[sequence - 1]
        calls.append(("receive", sequence))
        return callback, flow.t4.receive(db, cursor, callback)

    for n, seq in enumerate(parts.ORDER[case], 1):
        try:
            flow.before_replay(n - 1)
        except ValueError as first:
            if not loss or n != 3:
                raise
            assert first.args == (loss,)
            assert calls == [(op, i) for i in parts.ORDER[case][:2] for op in ("replay", "receive")]
            flow.require_prefix(2)
            assert _receiver_files(flow) == damaged
            assert (financial_rows(db), slots(db)) == retained
            return view, physical
        assert not (loss and n == 3), "lost receiver prefix admitted D3"
        actual, pending = request_and_receive(view.cursor, seq)
        assert pending.intake_xids[:-1] == view.cursor.intake_xids
        flow.retain(pending)
        intake, rows = _inspect(flow, pending, database, prior)
        assert rows == physical and intake.account == view.account and intake.receipts == view.receipts
        if rollback is not None and n == 3:
            # Same isolated-schema control as qa03_v1.reject_delivery. Refuse
            # the next OMS audit insert after the new posting and spend.
            db.execute(f"""ALTER TABLE oms_audit ADD CONSTRAINT stop_d3
                           CHECK (action <> 'T4' OR seq <= {prior.revision + 2})""")
            before = financial_rows(db), slots(db)
            with pytest.raises(CheckViolation) as caught:
                settle(db, flow.t4, pending)
            assert caught.value.diag.constraint_name == "stop_d3"
            try:
                assert _inspect(flow, pending, database, prior) == (intake, rows)
                assert (financial_rows(db), slots(db)) == before and len(slots(db)) == 2
                # The live T4 cursor is 3/2. A 2/2 Receiver.read would fail
                # before opening either receiver file. Read both in one fresh snapshot.
                assert _original_prefix(flow, 2) == confirmed
            except Exception as lookup:
                caught.value.add_note(f"Post-rollback evidence failed: {type(lookup).__name__}")
                raise caught.value from lookup
            rollback.append(caught.value)
            return intake, rows
        # Only the original cursor crosses this boundary. No result is returned by the writer.
        committed = q.read_after_exit(flow.schema, flow.t4, pending)
        view, rows = _inspect(flow, replace(pending, applied=n), database, prior)
        assert committed == view and view.receipts[:-1] == intake.receipts
        receipt = view.receipts[-1]
        assert receipt["result"] == parts.RESULTS[case][n - 1]
        assert receipt["before"] == intake.account and receipt["after"] == view.account
        assert receipt["source_sequence"] == str(seq) and receipt["callback_id"] == actual.callback_id
        assert rows[:len(physical)] == physical
        if n in (1, 3):
            assert len(rows) == len(physical) + 1 and view.posting == view.postings[-1]
        else:
            assert rows == physical and view.posting is None and view.account == intake.account
        physical = rows
        q.emit(case + "_JOINT", pending=asdict(pending), receipt=receipt, spend_rows=rows)
        before = financial_rows(db)
        assert slots(db)[-1][:3] == (n, pending.operation_id, None)
        flow.confirm(receipt)
        flow.require_prefix(n)
        assert financial_rows(db) == before
        assert slots(db)[-1][:3] == (n, pending.operation_id, str(flow.kept[-1].claim_xid))
        if rollback is not None and n == 2:
            confirmed = _original_prefix(flow, 2)
        if loss and n == 1:
            d1 = _original_prefix(flow, 1)
        if loss and n == 2:
            retained = financial_rows(db), slots(db)
            damaged = _lose_last(flow, d1, loss)
    return view, physical


def _run(db, ctx, vectors, root, case, fault=None, *, final_connect=connect, stopped=None):
    # Arm only after the immediate rollback checks. Keep the original across
    # source teardown, the final connection and the remaining assertions.
    if stopped is None:
        stopped = []
    assert not stopped
    try:
        _exercise(db, ctx, vectors, root, case, fault, final_connect, stopped)
    except Exception as lookup:
        if not stopped:
            raise
        first, = stopped
        first.add_note(f"Post-rollback final evidence failed: {type(lookup).__name__}")
        raise first from lookup


def _exercise(db, ctx, vectors, root, case, fault, final_connect, stopped):
    raw = q.INPUT.read_bytes()
    assert sha256(raw).hexdigest() == q.CHECKSUM
    qa = json.loads(raw)
    scenario, = (s for s in qa["scenarios"] if s["id"] == case)
    assert scenario["input"] == "I" and scenario["oracle"] == "filled_parts"
    assert scenario["actions"] == ["submit", *(parts.NAMES[i - 1] for i in parts.ORDER[case])]
    database = recovery._database(db)
    assert not ctx.portfolio.outstanding
    assert (ctx.portfolio.cash_cents, ctx.portfolio.shares, ctx.portfolio.reserved_cents) == (100000, 0, 0)
    calls = []
    lost = TimeoutError("PARTS_RETURN_LOST")

    def transport(inbox, message):
        calls.append(message.n)
        answer = _return_after_exit(inbox, message)
        if fault == "lost" and message.n == 2:
            raise lost
        if fault == "prior" and message.n == 2:
            return inbox.retained[0]
        return answer

    with mapped_parts(db, ctx, vectors, root, case, ledger_only=False) as (t4, source, initial, schema):
        assert schema == database[3] and t4.ledger_only is False
        cut, ticket, anchor = source.cut, t4.origin.attempt, t4.oms_anchor
        prior = q.committed(db, ticket)
        assert prior.revision == anchor[0] == 5 and prior.state["status"] == "OPEN"
        flow = Confirmations(schema, transport)
        q.emit(case + "_PARTS", scenario=scenario, fixture=q.CHECKSUM, database=database,
               anchor=anchor, checkpoint=asdict(cut.checkpoint), ticket=asdict(ticket))
        assert initial.cursor.received == initial.cursor.applied == 0
        flow.start(t4, initial.cursor, originals=cut.callbacks)
        assert _inspect(flow, initial.cursor, database, prior) == (initial, [])
        if fault == "rollback":
            view, physical = _deliver(db, flow, source, cut, database, prior, initial, rollback=stopped)
            assert len(stopped) == 1
            assert calls == [1, 2] and len(flow.kept) == len(flow.attempts) == 2
            assert view.cursor == flow.pending[2] and (view.cursor.received, view.cursor.applied) == (3, 2)
        elif fault in ("ACK_HEAD", "ACK_PREFIX"):
            view, physical = _deliver(db, flow, source, cut, database, prior, initial, loss=fault)
            assert calls == [1, 2] and source.cut == cut
            assert (view.cursor.received, view.cursor.applied) == (2, 2)
        elif fault:
            with pytest.raises(TimeoutError if fault == "lost" else ValueError) as caught:
                _deliver(db, flow, source, cut, database, prior, initial)
            if fault == "lost":
                assert caught.value is lost and flow.attempts[-1].returned is False
            else:
                assert caught.value.args == ("ACK_RETURN_MISMATCH",)
                assert flow.attempts[-1].response is flow.kept[0]
            assert calls == [1, 2] and len(flow.kept) == 1 and len(flow.pending) == len(flow.attempts) == 2
            assert len(flow.observed) == 2 and flow.observed[-1].message.n == 2
            assert len(slots(db)) == 2
            mark = replace(flow.pending[-1], applied=2)
            view, physical = _inspect(flow, mark, database, prior)
            assert view.receipts[-1]["result"] == parts.RESULTS[case][1]
            assert source.cut == cut
        else:
            view, physical = _deliver(db, flow, source, cut, database, prior, initial)
            assert calls == [1, 2, 3, 4, 5]
            streams = parts._terminal(source, cut, anchor[0] + 5)
    tip = None if fault else source.cut.checkpoint
    if fault == "rollback":
        assert source.pipe.closed
    assert _inspect(flow, view.cursor, database, prior, tip=tip, open_reader=final_connect) == (view, physical)
    if fault in ("rollback", "ACK_HEAD", "ACK_PREFIX"):
        assert q.counts(db) == (1, 1, 0) and len(slots(db)) == 2
        return
    if fault:
        assert flow._read(flow.pending[-1]) == flow.observed
        return
    flow.after_exit(5, tip)
    oracle = qa["oracles"]["filled_parts"]
    assert source.counters["C"] == oracle["calls"] == 1
    assert source.counters["S"] == len(streams["outcomes"]) == oracle["submissions"] == 1
    assert len(streams["fills"]) == len(physical) == oracle["ledger_business_events"] == 2
    assert q.counts(db) == (2, 2, oracle["releases"]) == (2, 2, 0)
    assert streams["balances"] == [["USD", oracle["cash"]]] == [["USD", view.account["cash"]["USD"]]]
    assert streams["positions"] == [["SYNTH", int(oracle["position"])]]
    assert view.account["position"]["qty"] == oracle["position"]
    assert view.account["reserved_usd"] == oracle["reserved"]
    q.emit(case + "_DURABLE", account=view.account, counters=source.counters,
           batch_spend_release=q.counts(db), confirmations=len(flow.kept))


@pytest.mark.parametrize("case", ["S11", "S12"])
def test_parts_durable(db, ctx, vectors, tmp_path, case):
    _run(db, ctx, vectors, tmp_path / case, case)


@pytest.mark.parametrize("case,fault", [("S11", "prior"), ("S12", "lost")])
def test_parts_ack_stops_d3(db, ctx, vectors, tmp_path, case, fault):
    _run(db, ctx, vectors, tmp_path / case, case, fault)


@pytest.mark.parametrize("case,reason", [
    ("S11", "ACK_HEAD"), ("S11", "ACK_PREFIX"),
    ("S12", "ACK_HEAD"), ("S12", "ACK_PREFIX"),
])
def test_parts_prefix_loss_before_d3(db, ctx, vectors, tmp_path, case, reason):
    _run(db, ctx, vectors, tmp_path / case, case, reason)


@pytest.mark.parametrize("case", ["S11", "S12"])
def test_parts_d3_joint_rollback(db, ctx, vectors, tmp_path, case):
    _run(db, ctx, vectors, tmp_path / case, case, "rollback")


def test_parts_d3_rollback_final_read_lost(db, ctx, vectors, tmp_path):
    stopped, opens = [], []
    lost = ConnectionError("FINAL_READ_LOST")
    schema = recovery._database(db)[3]

    def unavailable(name):
        opens.append(name)
        raise lost

    with pytest.raises(CheckViolation) as caught:
        _run(db, ctx, vectors, tmp_path / "S11", "S11", "rollback",
             final_connect=unavailable, stopped=stopped)
    first, = stopped
    assert opens == [schema] and first.diag.constraint_name == "stop_d3"
    assert caught.value is first and first.__cause__ is lost
    assert first.__notes__[-1] == "Post-rollback final evidence failed: ConnectionError"


def test_parts_ledger_only_rejected(db, ctx, vectors, tmp_path):
    with mapped_parts(db, ctx, vectors, tmp_path / "S11", "S11", ledger_only=True) as setup:
        t4, source, initial, schema = setup
        pending = t4.receive(db, initial.cursor, source.request("replay_part", 2))
        before = financial_rows(db)
        with pytest.raises(HistoryError) as caught:
            settle(db, t4, pending)
        assert caught.value.args == ("OMS_SPEND_MISMATCH",)
        with connect(schema) as reader:
            with pytest.raises(HistoryError) as caught:
                observe(reader, t4, pending)
            assert caught.value.args == ("OMS_SPEND_MISMATCH",)
            assert t4.observe(reader, pending).cursor == pending
            assert financial_rows(reader) == before and not slots(reader)
            assert q.counts(reader) == (0, 0, 0)
            local = q.committed(reader, t4.origin.attempt)
            assert local.state["status"] == "OPEN" and local.state["reserved"] == 10000
