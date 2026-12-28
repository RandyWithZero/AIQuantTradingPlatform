"""S07/S08 on the #61 + #62 combination. One isolated database per node."""

import json
from dataclasses import asdict, replace
from decimal import Decimal
from hashlib import sha256

import pytest

from backend.oms import store
from backend.oms.qa03 import observe
from tests.acceptance.simulator import qa03_s07_s08 as recovery
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_confirmation import Confirmations
from tests.acceptance.simulator.qa03_consumption_ack import _return_after_exit
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.core.qa03_ack import financial_rows, slots
from tests.core.qa03_recovery import original
from tests.oms.conftest import connect
from tests.risk.conftest import ctx, vectors  # noqa: F401


def _start(db, ctx, vectors, root, case, flow):
    data = q.INPUT.read_bytes()
    assert sha256(data).hexdigest() == q.CHECKSUM
    qa = json.loads(data)
    scenario, = (s for s in qa["scenarios"] if s["id"] == case)
    assert scenario["actions"] == {
        "S07": ["accept_H3_drop_ack_disconnect", "replay_I", "H7_missing_page",
                "H7_original_filled_E1", "late_E1"],
        "S08": ["crash_H4", "restart", "H7_wrong_digest", "H7_original_open", "E1"],
    }[case]
    # #62 Capture.send records both actual H7 copies BEFORE forwarding to
    # #61. Never build a proof from the successful packet or the mapping.
    t4, gateway, call, cut = original(db, ctx, vectors, root, case)
    proof = t4.recovery
    assert proof.case == case and proof.database[3] == flow.schema
    assert proof.call_xid == call.xid and proof.owners == call.owners
    assert proof.rejected_digest != proof.complete_digest
    assert proof.first.revision == 1 and proof.rejected.revision + 1 == proof.mapped.revision
    assert proof.mapped.revision == (4 if case == "S07" else 3)
    assert cut.checkpoint == t4.checkpoint and len(cut.records) == 11
    assert cut.callbacks[-1].position == (9 if case == "S07" else 11)
    recovery._check_venue(gateway, call, case, cut)
    with connect(flow.schema) as reader:
        with reader.transaction():
            tx = store.committed(reader)
            proof.verify_history(tx, t4.oms_anchor, 0)
            assert tx.get("mapping") == recovery._mapping(cut.outcome)
            assert tx.state["reserved"] == 10000 and "qa03_spend" not in tx.facts
            assert "release" not in tx.facts
    view = t4.initialize(db)
    assert q.economics(view.account) == (1000, 0, 100, 0)
    assert q.counts(db) == (0, 0, 0) and not view.receipts
    flow.start(t4, view.cursor)
    q.emit(case + "_OPEN", fixture=q.CHECKSUM, anchor=t4.oms_anchor,
           proof=asdict(proof), original_reserve=tx.get("reserve"), mapping=tx.get("mapping"))
    return gateway, call, cut, view, qa


def _read(flow, expected, *, tip=None):
    """Join the first physical batch, spend, decision and OMS audit even on D2."""
    t4 = flow.t4
    ticket = t4.origin.attempt
    with connect(flow.schema) as reader:
        view = observe(reader, t4, expected, final_checkpoint=tip)
        assert view.cursor == expected and q.counts(reader) == (1, 1, 0)
        assert reader.execute("SELECT state->'frozen', revision FROM oms_control").fetchall() == [
            (True, 5 + expected.applied)]
        row, = reader.execute("""
            SELECT b.xmin::text, s.xmin::text, r.xmin::text, a.xmin::text, s.body
            FROM t4_batch b JOIN oms_fact s ON s.identity=b.execution_id AND s.kind='qa03_spend'
            JOIN t4_receipt r ON r.n=b.n
            JOIN oms_audit a ON a.seq=%s+b.n AND a.action='T4' AND a.result='BOOKED'
            WHERE b.n=1
        """, (t4.oms_anchor[0],)).fetchall()
        assert len(set(row[:4])) == 1 and row[4] == asdict(view.posting)
        assert row[4] == dict(n=1, ref=ticket.ref, attempt_id=ticket.attempt_id,
                              reservation_id=ticket.reservation_id, execution_id=t4.execution_id,
                              transaction_id=flow.pending[0].operation_id, shares=10,
                              debit_cents=10000, credit_cents=10000, consumed_cents=10000)
        return view, row, financial_rows(reader)


def _deliver(db, flow, gateway, call, cut, opening, e1):
    case = flow.t4.recovery.case
    view, booked = opening, None
    for n in range(1, 3 if case == "S07" else 2):
        fill = cut.callbacks[1]
        if n == 2:
            # Check the actual D1 return against the independent receipt
            # before even requesting the late callback from the original log.
            flow.require_prefix(1)
            late, = gateway.replay("oms", call.ref, (2,))
            assert late == fill
            fill = late
        payload = gateway.verify_callback("oms", call.ref, fill)["payload"]
        assert (payload["execution_id"], payload["qty_delta"], payload["price"], payload["fee"]) == (
            e1["execution_id"], e1["quantity_delta"], e1["price"], e1["fee"])
        pending = flow.t4.receive(db, view.cursor, fill)
        flow.retain(pending)
        with connect(flow.schema) as reader:
            intake = observe(reader, flow.t4, pending)
            assert intake == replace(view, cursor=pending)
            assert q.counts(reader) == (n - 1, n - 1, 0)
            assert len(slots(reader)) == n - 1
        expected = replace(pending, applied=n)
        # Only the intake cursor crosses to the T4 writer. Never retry settlement.
        posted = q.read_after_exit(flow.schema, flow.t4, pending)
        current, physical, baseline = _read(flow, expected)
        assert current == posted and current.receipts[:-1] == view.receipts
        audit = current.receipts[-1]
        assert audit["before"] == view.account and audit["after"] == current.account
        assert audit["callback_id"] == fill.callback_id and audit["transaction_id"] == pending.operation_id
        delta = tuple(b - a for a, b in zip(q.economics(view.account),
                                             q.economics(current.account), strict=True))
        if n == 1:
            cost = Decimal(e1["price"]) * int(e1["quantity_delta"]) + Decimal(e1["fee"])
            assert delta == (-cost, 10, -cost, 1) and cost == 100
            assert audit["result"] == "BOOKED" and audit["batch"] is not None
            booked = physical
        else:
            assert delta == (0, 0, 0, 0) and audit["result"] == "DUPLICATE" and audit["batch"] is None
            assert current.account == view.account and physical == booked
        assert q.economics(current.account) == (900, 10, 0, 1)
        assert current.account["status"] == "FILLED"
        recovery._check_venue(gateway, call, case, cut)
        q.emit(case + "_T4", ordinal=n, cursor=asdict(expected), audit=audit, delta=delta,
               batch_xmin=physical[0], spend_xmin=physical[1], spend=physical[4], releases=0)
        flow.confirm(audit)
        flow.require_prefix(n)
        assert financial_rows(db) == baseline
        view = current
    return view, booked


@pytest.mark.parametrize("case", ["S07", "S08"])
def test_recovered_order_settles_once(db, ctx, vectors, tmp_path, case):
    schema, = db.execute("SELECT current_schema()").fetchone()
    flow = Confirmations(schema, _return_after_exit)
    gateway, call, cut, opening, qa = _start(db, ctx, vectors, tmp_path / case, case, flow)
    view, booked = _deliver(db, flow, gateway, call, cut, opening, qa["executions"]["E1"])
    count = 2 if case == "S07" else 1
    flow.require_prefix(count)
    before = financial_rows(db), slots(db)
    revision, = db.execute("SELECT revision FROM oms_control").fetchone()
    assert revision == 5 + count
    packet = gateway.query("oms", call.ref, revision)
    assert gateway.complete("oms", call.ref, packet, revision) is True
    final = call.read(cut.checkpoint)
    assert final.records[:-1] == cut.records and final.callbacks == cut.callbacks
    assert tuple(packet.records) == final.records and packet.watermark == 12
    recovery._check_venue(gateway, call, case, final)
    flow.after_exit(count, final.checkpoint)
    restored, physical, rows = _read(flow, view.cursor, tip=final.checkpoint)
    assert restored == view and physical == booked and (rows, slots(db)) == before
    streams = q.filled_streams(final)
    assert {p["stream"]: p["rows"] for p in packet.pages} == streams
    oracle = qa["oracles"]["filled_once"]
    assert streams["balances"] == [["USD", oracle["cash"]]]
    assert streams["positions"] == [["SYNTH", int(oracle["position"])]]
    assert restored.account["reserved_usd"] == oracle["reserved"]
    assert q.counts(db) == (oracle["ledger_business_events"], 1, oracle["releases"])
    assert streams["orders"][0]["leaves"] == 0 and not streams["corrections"]
    assert gateway.counters("oms")["C"] == oracle["calls"] == 1
    assert len(streams["outcomes"]) == oracle["submissions"] == 1
    assert len(streams["fills"]) == oracle["ledger_business_events"] == 1
    q.emit(case + "_FINAL", ref=call.ref, checkpoint=asdict(final.checkpoint), account=restored.account,
           counters=gateway.counters("oms"), batch_spend_release=q.counts(db), slots=before[1])


@pytest.mark.parametrize("fault", ["return-only", "lost", "wrong-type"])
def test_s07_d1_ack_stops_late_e1(db, ctx, vectors, tmp_path, fault):
    schema, = db.execute("SELECT current_schema()").fetchone()
    calls = []
    first = TimeoutError("ACK_RETURN_LOST")

    def transport(inbox, message):
        calls.append((message, financial_rows(db), slots(db)))
        assert message.n == len(calls) == 1
        if fault == "return-only":
            return True
        receipt = _return_after_exit(inbox, message)
        if fault == "lost":
            raise first
        return replace(receipt, message=replace(receipt.message, n=True))

    flow = Confirmations(schema, transport)
    gateway, call, cut, opening, qa = _start(db, ctx, vectors, tmp_path / fault, "S07", flow)
    with pytest.raises(TimeoutError if fault == "lost" else ValueError) as caught:
        _deliver(db, flow, gateway, call, cut, opening, qa["executions"]["E1"])
    (message, financial, claims), = calls
    pending, = flow.pending
    attempt, = flow.attempts
    assert attempt.message is message and flow.kept == ()
    if fault == "return-only":
        assert caught.value.args == ("ACK_UNCONFIRMED",) and flow.observed is None
        assert attempt.returned is True and attempt.response is True
    else:
        receipt, = flow.observed
        assert receipt.message == message and type(receipt.message.n) is int
        if fault == "lost":
            assert caught.value is first and attempt.returned is False and attempt.response is None
        else:
            assert caught.value.args == ("ACK_RETURN_MISMATCH",)
            assert attempt.returned is True and attempt.response.message.n is True
    # No D2 intake, ACK retry, final barrier, release or second settlement.
    view, _, rows = _read(flow, replace(pending, applied=1))
    assert (view.cursor.received, view.cursor.applied) == (1, 1)
    assert (rows, slots(db)) == (financial, claims) and len(claims) == 1
    recovery._check_venue(gateway, call, "S07", cut)
