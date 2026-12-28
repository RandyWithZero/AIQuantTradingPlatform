"""S24 joint settlement. One serial parent and a fresh isolated lab per node."""

from dataclasses import asdict, replace

import pytest
from psycopg.errors import CheckViolation

from backend.core.contracts import SCOPE
from backend.core.ledger import HistoryError
from backend.oms.qa03 import observe, settle
from backend.risk.dispatch import existing_access
from backend.simulator.consumption import enroll
from backend.simulator.source import _transaction
from tests.acceptance.simulator import qa03_s05 as recovery
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_confirmation import Confirmations
from tests.acceptance.simulator.qa03_parts_settlement import _economic_rows, _original_prefix
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.core.qa03_ack import financial_rows, slots
from tests.core.qa03_s24_t4 import _first
from tests.oms.conftest import connect
from tests.risk.conftest import ctx, vectors  # noqa: F401


ORDER = (2, 5, 4, 3)
RESULTS = ("BOOKED", "BOOKED", "STATUS", "STATUS")


class CancelFlow(Confirmations):
    def __init__(self, db, ctx, vectors, root, transport=None):
        assert not ctx.portfolio.outstanding
        assert (ctx.portfolio.cash_cents, ctx.portfolio.shares, ctx.portfolio.reserved_cents) == (100000, 0, 0)
        t4, self.source, self.qa, self.database = _first(db, ctx, vectors, root, ledger_only=False)
        super().__init__(self.database[3], transport)
        self.t4 = t4
        self.prior = q.committed(db, t4.origin.attempt)
        assert self.prior.revision == t4.oms_anchor[0] == 5
        assert self.prior.state["status"] == "OPEN" and self.prior.state["reserved"] == 10000
        assert t4.s24_callbacks == self.source.cut.callbacks and len(t4.s24_callbacks) == 3
        self.parts_plan = ((t4.s24_callbacks[1], "BOOKED"),)
        assert t4.part_callbacks() == (self.parts_plan[0][0],)
        self.view = t4.initialize(db)
        self.rows = []
        assert self.inspect(self.view.cursor) == (self.view, [])
        enroll(self.connect, t4, self.view.cursor)

    def inspect(self, cursor, tip=None):
        """Join actual batch, original spend, decision and OMS audit on a fresh connection."""
        with connect(self.schema) as reader:
            assert recovery._database(reader) == self.database
            view = observe(reader, self.t4, cursor, final_checkpoint=tip)
            local = q.committed(reader, self.t4.origin.attempt)
            n = cursor.applied
            batches = min(n, 2)
            qty = (0, 4, 10)[batches]
            assert local.revision == self.prior.revision + n
            assert local.state == dict(self.prior.state, reserved=10000 - qty * 1000,
                                       status=("OPEN", "PARTIAL", "FILLED")[batches])
            assert {k: v for k, v in local.facts.items() if k != "qa03_spend"} == self.prior.facts
            assert q.economics(view.account) == (1000 - qty * 10, qty, 100 - qty * 10, batches)
            assert view.account["status"] == ("ACCEPTED", "PARTIAL", "FILLED")[batches]
            assert q.counts(reader) == (batches, batches, 0)
            rows = _economic_rows(reader)
            assert len(rows) == batches and rows[:len(self.rows)] == self.rows
            for i, (row, posting) in enumerate(zip(rows, view.postings, strict=True), 1):
                key, shares = ("qa-p1", 4) if i == 1 else ("qa-p2", 6)
                assert row[:5] == (i, key, shares, shares * 1000, self.pending[i - 1].operation_id)
                assert len(set(row[5:9])) == 1 and row[9] == asdict(posting)
            return view, rows

    def verify_current(self, tip=None):
        assert self.inspect(self.view.cursor, tip) == (self.view, self.rows)
        n = self.view.cursor.applied
        self.require_prefix(n)
        assert self._read(self.pending[-1], tip) == self.kept
        _original_prefix(self, n)

    def advance(self, db, revision):
        self.source.inspect(self.qa, revision, 4 if revision == 3 else 6)
        cut = self.source.cut
        self.t4 = self.t4.advance_s24(db, self.view.cursor, cut.checkpoint)
        # Extend only from the new source cut. Never replace the original D1 or re-enroll.
        if revision == 4:
            self.parts_plan += tuple((cut.callbacks[s - 1], result)
                                     for s, result in zip(ORDER[1:], RESULTS[1:], strict=True))
        assert self.t4.part_callbacks() == tuple(cb for cb, _ in self.parts_plan)
        self.verify_current()

    def receive(self, db, callback):
        n = self.view.cursor.applied + 1
        assert (callback, RESULTS[n - 1]) == self.parts_plan[n - 1]
        pending = self.t4.receive(db, self.view.cursor, callback)
        assert pending.intake_xids[:-1] == self.view.cursor.intake_xids
        self.retain(pending)
        intake, rows = self.inspect(pending)
        assert rows == self.rows and intake == replace(self.view, cursor=pending, posting=None)
        return intake

    def deliver(self, db, callback):
        intake = self.receive(db, callback)
        pending = intake.cursor
        n = pending.received
        committed = q.read_after_exit(self.schema, self.t4, pending)
        view, rows = self.inspect(replace(pending, applied=n))
        assert view == committed and view.receipts[:-1] == intake.receipts
        audit = view.receipts[-1]
        assert audit["before"] == intake.account and audit["after"] == view.account
        assert audit["source_sequence"] == str(ORDER[n - 1]) and audit["callback_id"] == callback.callback_id
        assert audit["result"] == RESULTS[n - 1] and audit["transaction_id"] == pending.operation_id
        delta = tuple(b - a for a, b in zip(q.economics(intake.account), q.economics(view.account), strict=True))
        assert delta == ((-40, 4, -40, 1), (-60, 6, -60, 1), (0, 0, 0, 0), (0, 0, 0, 0))[n - 1]
        if n <= 2:
            assert view.posting == view.postings[-1] and audit["execution_id"] == view.posting.execution_id
        else:
            assert audit["execution_id"] is audit["batch"] is view.posting is None
            assert view.account == intake.account and view.postings == intake.postings
        self.view, self.rows = view, rows
        q.emit("S24_JOINT", cursor=asdict(pending), decision=audit, delta=delta, spend_rows=rows)
        before = financial_rows(db)
        assert slots(db)[-1][:3] == (n, pending.operation_id, None)
        self.confirm(audit)
        self.require_prefix(n)
        assert slots(db)[-1][:3] == (n, pending.operation_id, str(self.kept[-1].claim_xid))
        assert financial_rows(db) == before

    def cancel_and_match(self, db, ctx):
        gateway, ref = self.source.gateway, self.t4.origin.attempt.ref
        self.source.inspect(self.qa, 2, 3)
        assert existing_access(replace(ctx.session, principal="oms", role="RECOVERY", operation="CANCEL"),
                               "CANCEL", SCOPE)
        self.verify_current()
        assert self.view.cursor.applied == 1
        result = gateway.cancel("oms", ref)
        assert result == "CANCEL_PENDING"
        self.advance(db, 3)
        assert q.economics(self.view.account) == (960, 4, 60, 1)
        part = self.qa["executions"]["P2"]
        fill = gateway.match("venue", ref, part["execution_id"], int(part["quantity_delta"]), part["price"])
        self.advance(db, 4)
        return fill

    def cancel_and_finish(self, db, ctx):
        gateway, ref = self.source.gateway, self.t4.origin.attempt.ref
        self.deliver(db, self.cancel_and_match(db, ctx))
        self.verify_current()
        assert gateway.finish("venue", ref, "CANCELLED") == "FILLED"
        streams = self.source.inspect(self.qa, 4, 6)
        for seq in ORDER[2:]:
            self.verify_current()
            late, = gateway.replay("oms", ref, (seq,))
            self.deliver(db, late)
        self.verify_current()
        revision = self.prior.revision + 4
        snapshot = gateway.query("oms", ref, revision)
        assert gateway.complete("oms", ref, snapshot, revision) is True
        assert snapshot.watermark == 11 and gateway.reread("oms", ref, 11) == snapshot
        assert self.source.inspect(self.qa, 5, 6) == streams
        assert tuple(snapshot.records) == self.source.cut.records
        pages = {}
        for page in snapshot.pages:
            rows = pages.setdefault(page["stream"], [])
            assert page["index"] == len(rows)
            rows.extend(page["rows"])
        assert len(pages) == 7 and len(snapshot.pages) == 8 and pages == streams
        self.verify_current(self.source.cut.checkpoint)
        oracle = self.qa["oracles"]["filled_parts"]
        calls = gateway.counters("oms")["C"]
        assert calls == oracle["calls"] == 1
        assert len(streams["outcomes"]) == oracle["submissions"] == 1
        assert len(self.rows) == len(streams["fills"]) == oracle["ledger_business_events"] == 2
        assert self.view.account["cash"]["USD"] == oracle["cash"] == "900.00"
        assert self.view.account["position"]["qty"] == oracle["position"] == "10"
        assert self.view.account["reserved_usd"] == oracle["reserved"] == "0.00"
        assert oracle["releases"] == 0
        q.emit("S24_FINAL", calls=calls, accepted=streams["outcomes"], batches=self.rows,
               account=self.view.account, receipts=[asdict(r) for r in self.kept])


def test_s24_joint_cancel(db, ctx, vectors, tmp_path):
    flow = CancelFlow(db, ctx, vectors, tmp_path / "S24")
    flow.deliver(db, flow.t4.s24_callbacks[1])
    flow.cancel_and_finish(db, ctx)


def test_s24_receipt_lost_before_cancel(db, ctx, vectors, tmp_path):
    flow = CancelFlow(db, ctx, vectors, tmp_path / "S24")
    flow.deliver(db, flow.t4.s24_callbacks[1])
    # Lose the receipt after a genuine successful return and readback. The head still names D1.
    original, = flow.kept
    before = financial_rows(db), slots(db)
    with _transaction(flow.t4.root / "consumption", "rw") as writer:
        deleted = writer.execute("DELETE FROM receipts WHERE n=1 AND receipt_id=?", (original.receipt_id,))
        assert deleted.rowcount == 1
    with pytest.raises(ValueError) as caught:
        flow.cancel_and_finish(db, ctx)
    assert caught.value.args == ("ACK_HEAD",)
    flow.require_prefix(1)
    flow.source.inspect(flow.qa, 2, 3)
    assert flow.inspect(flow.view.cursor) == (flow.view, flow.rows)
    assert (financial_rows(db), slots(db)) == before


@pytest.mark.parametrize("fault,reason", [
    ("return-only", "ACK_UNCONFIRMED"), ("wrong-type", "ACK_RETURN_MISMATCH"),
], ids=["return-only", "wrong-type"])
def test_s24_ack_stops_cancel(db, ctx, vectors, tmp_path, fault, reason):
    calls = []

    def transport(inbox, message):
        calls.append(message.n)
        if fault == "return-only":
            return True
        receipt = inbox.deliver(message)
        return replace(receipt, message=replace(message, n=True))

    flow = CancelFlow(db, ctx, vectors, tmp_path / "S24", transport)
    with pytest.raises(ValueError) as caught:
        flow.deliver(db, flow.t4.s24_callbacks[1])
        flow.cancel_and_finish(db, ctx)
    assert caught.value.args == (reason,)
    assert calls == [1] and not flow.kept and len(flow.attempts) == 1 and flow.attempts[0].returned is True
    if fault == "return-only":
        assert flow.observed is None
    else:
        assert len(flow.observed) == 1 and flow.observed[0].message.n == 1
    flow.source.inspect(flow.qa, 2, 3)
    assert flow.inspect(flow.view.cursor) == (flow.view, flow.rows)
    assert flow.view.cursor.received == flow.view.cursor.applied == 1


@pytest.mark.parametrize("target,reason", [
    ("batch", "T4_BATCH_TRANSACTION"), ("spend", "T4_SPEND_TRANSACTION"),
], ids=["batch", "spend"])
def test_s24_rewritten_p1_stops_cancel(db, ctx, vectors, tmp_path, target, reason):
    flow = CancelFlow(db, ctx, vectors, tmp_path / "S24")
    flow.deliver(db, flow.t4.s24_callbacks[1])
    if target == "batch":
        changed = db.execute("UPDATE t4_batch SET shares=shares WHERE n=1")
    else:
        changed = db.execute("UPDATE oms_fact SET body=body WHERE kind='qa03_spend' AND identity='qa-p1'")
    assert changed.rowcount == 1
    before = financial_rows(db), slots(db), _original_prefix(flow, 1)
    with pytest.raises(HistoryError) as caught:
        flow.cancel_and_finish(db, ctx)
    assert caught.value.args == (reason,)
    flow.source.inspect(flow.qa, 2, 3)
    assert (financial_rows(db), slots(db), _original_prefix(flow, 1)) == before
    assert q.counts(db) == (1, 1, 0) and len(flow.attempts) == 1
    assert q.committed(db, flow.t4.origin.attempt).state["reserved"] == 6000


def test_s24_p2_joint_rollback(db, ctx, vectors, tmp_path):
    flow = CancelFlow(db, ctx, vectors, tmp_path / "S24")
    flow.deliver(db, flow.t4.s24_callbacks[1])
    intake = flow.receive(db, flow.cancel_and_match(db, ctx))
    assert (intake.cursor.received, intake.cursor.applied) == (2, 1)
    # Reject the audit after both the second batch and spend have been staged.
    db.execute("""ALTER TABLE oms_audit ADD CONSTRAINT stop_s24_d2
                  CHECK (action <> 'T4' OR seq <= 6)""")
    before = financial_rows(db), slots(db), _original_prefix(flow, 1)
    with pytest.raises(CheckViolation) as caught:
        settle(db, flow.t4, intake.cursor)
    assert caught.value.diag.constraint_name == "stop_s24_d2"
    assert flow.inspect(intake.cursor) == (intake, flow.rows)
    assert (financial_rows(db), slots(db), _original_prefix(flow, 1)) == before
    assert len(flow.attempts) == 1 and q.counts(db) == (1, 1, 0)
    flow.source.inspect(flow.qa, 4, 6)
