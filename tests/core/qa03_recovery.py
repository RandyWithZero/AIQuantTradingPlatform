"""Explicit S07/S08 nodes on the #61 combination. One fresh Ops lab per node."""

import json
import signal
from contextlib import ExitStack
from dataclasses import asdict, replace
from hashlib import sha256
from uuid import uuid4

import pytest

from backend.core.contracts import digest
from backend.core.ledger import HistoryError
from backend.core.recovery import Recovery
from backend.core.t4 import T4
from backend.oms import store
from backend.oms.qa03 import observe, settle
from backend.risk.model import Keys
from backend.simulator.gateway import Gateway
from backend.simulator.proof import Snapshot
from tests.acceptance.simulator import qa03_s05 as restart
from tests.acceptance.simulator import qa03_s06 as workers
from tests.acceptance.simulator import qa03_s07_s08 as scenarios
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_confirmation import Confirmations
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.core.qa03_t4 import matched
from tests.oms.conftest import connect
from tests.risk.conftest import ctx, vectors  # noqa: F401


class Capture:
    """Forward the original #61 pipe unchanged. Retain both outgoing H7 copies."""

    def __init__(self, pipe, db):
        self.pipe, self.db = pipe, db
        self.poll, self.recv = pipe.poll, pipe.recv
        self.transfers = []

    def send(self, value):
        if type(value) is tuple:
            snapshot, checkpoint = value
            assert type(snapshot) is Snapshot
            # The worker cannot enter T3 until the second packet reaches it.
            owner, = self.db.execute("""
                SELECT xmin::text,fingerprint FROM oms_control
                WHERE revision=4 AND NOT damaged
            """).fetchall()
            self.transfers.append((owner, checkpoint, digest(asdict(snapshot))))
        self.pipe.send(value)


def original(db, ctx, vectors, root, case):
    data = q.INPUT.read_bytes()
    assert sha256(data).hexdigest() == q.CHECKSUM
    qa = json.loads(data)
    scenario, = (row for row in qa["scenarios"] if row["id"] == case)
    e1 = qa["executions"]["E1"]
    assert scenario["input"] == e1["order_alias"] == "I" and scenario["oracle"] == "filled_once"
    assert not ctx.portfolio.outstanding
    assert (ctx.portfolio.cash_cents, ctx.portfolio.shares, ctx.portfolio.reserved_cents) == (100000, 0, 0)
    raw, ctx = q.project(qa, ctx, vectors)
    database = restart._database(db)
    origin = restart.Origin(database[3], database, restart._empty(db, root), raw,
                            Keys(*(str(uuid4()) for _ in range(4))))
    # Reuse both OMS workers and the H7 exchange. Only the parent retains evidence.
    with ExitStack() as stack:
        pipe, writer = stack.enter_context(workers._worker(scenarios._submit, origin, ctx, root, case))
        call, session, local, review = q.receive(pipe)
        assert restart._locked_session(db, origin, call.backend, call.xid) == session
        ticket = call.source.attempt
        gateway = Gateway(call.config, call.source, local, review, q.SESSIONS.get,
                          fault="LOSE_ACK" if case == "S07" else None, source_dir=root)
        gateway.preflight(ticket.owner, ticket)
        assert gateway.lookup("oms", call.ref) is None
        try:
            response = gateway.submit(ticket.owner, ticket)
        except TimeoutError as error:
            assert case == "S07" and error.args == ("ACK_LOST",)
            response = error
        first = call.read()
        scenarios._check_venue(gateway, call, case, first)
        pipe.send(response)
        if case == "S08":
            assert response == first.outcome and q.receive(pipe) == ("H4", response.response)
            assert restart._locked_session(db, origin, call.backend, call.xid) == session
            writer.kill()
            writer.join(30)
            assert writer.exitcode == -signal.SIGKILL
            restart._await_exit(origin, call, session, stage="H4")
            with db.transaction():
                scenarios._verify(store.committed(db), origin, ctx, call, 3)
            pipe, writer = stack.enter_context(workers._worker(scenarios._restart, origin, ctx, call))
        capture = Capture(pipe, db)
        mapped = scenarios._queries(db, capture, writer, origin, ctx, call, gateway,
                                    local, review, first, case, e1, False)
    (owner, rejected, bad), (again, checkpoint, good) = capture.transfers
    cut, xid = mapped
    assert owner == again and checkpoint == cut.checkpoint
    proof = Recovery(case, database[:7], call.owners, call.xid, *owner, xid,
                     first.checkpoint, rejected, checkpoint, bad, good)
    q.emit("recovery_handoff", proof=asdict(proof), scenario=scenario)
    with db.transaction():
        scenarios._verify(store.committed(db), origin, ctx, call, 5, mapped=mapped)
        anchor, = db.execute("SELECT revision,fingerprint FROM oms_control").fetchall()
    if case == "S07":
        fill, = gateway.replay("oms", call.ref, (2,))
    else:
        fill = scenarios._match(gateway, call.ref, e1)
    gateway.verify_callback("oms", call.ref, fill)
    current = call.read(checkpoint)
    assert current.callbacks[1] == fill and current.records[:proof.watermark] == cut.records
    assert current.callbacks[2].position == (9 if case == "S07" else 11)
    assert len(current.records) == 11
    report = replace(ctx.session, principal="sim1", role="LOCAL_SIM", operation="REPORT")
    t4 = T4(call.source, call.plan.binding_hash, report, root, call.config, q.SESSIONS.get,
            current.checkpoint, qa["initial_state"]["cash"], e1["execution_id"], anchor,
            recovery=proof)
    return t4, gateway, call, current


def frozen(db, remaining, n):
    with db.transaction():
        tx = store.committed(db)
        assert tx.state["frozen"] is True and tx.state["since"] is None
        assert tx.state["reserved"] == remaining and tx.get("reserve")["reserved_cents"] == 10000
        assert tx.state["status"] == ("FILLED" if n else "OPEN")
        assert tx.revision == 5 + n and "release" not in tx.facts
        assert q.counts(db) == (min(n, 1), min(n, 1), 0)


@pytest.mark.parametrize("case", ["S07", "S08"])
def test_frozen_original(db, ctx, vectors, tmp_path, case):
    t4, gateway, call, current = original(db, ctx, vectors, tmp_path / case, case)
    schema = t4.recovery.database[3]
    view = t4.initialize(db)
    assert q.economics(view.account) == (1000, 0, 100, 0)
    frozen(db, 10000, 0)
    confirmations = Confirmations(schema)
    confirmations.start(t4, view.cursor)
    for n in range(1, 3 if case == "S07" else 2):
        fill = current.callbacks[1]
        if n == 2:
            confirmations.require_prefix(1)
            late, = gateway.replay("oms", call.ref, (2,))
            gateway.verify_callback("oms", call.ref, late)
            assert late == fill
            fill = late
        pending = t4.receive(db, view.cursor, fill)
        confirmations.retain(pending)
        if n == 1:
            posted = q.read_after_exit(schema, t4, pending)
        else:
            posted = settle(db, t4, pending)
            assert posted.posting == view.posting and posted.account == view.account
            assert posted.receipts[:-1] == view.receipts and posted.receipts[-1]["batch"] is None
        with connect(schema) as reader:
            view = observe(reader, t4, replace(pending, applied=n))
        assert view == posted and q.economics(view.account) == (900, 10, 0, 1)
        assert view.account["fx_as_of"] is view.account["total_value"] is None
        assert view.posting.consumed_cents == view.posting.debit_cents == view.posting.credit_cents == 10000
        assert view.receipts[-1]["result"] == ("BOOKED" if n == 1 else "DUPLICATE")
        frozen(db, 0, n)
        evidence = q.durable_rows(db)
        confirmations.confirm(view.receipts[-1])
        confirmations.require_prefix(n)
        assert q.durable_rows(db) == evidence
        frozen(db, 0, n)
        scenarios._check_venue(gateway, call, case, current)
        q.emit(case, n=n, operation=pending.operation_id, verdict=view.receipts[-1]["result"],
               ack=confirmations.kept[-1].receipt_id, counts=q.counts(db), frozen=True)


@pytest.mark.parametrize("case", ["S07", "S08"])
@pytest.mark.parametrize("fault,reason", [
    pytest.param("recover", "T4_RECOVERY_TRANSACTION", id="recover"),
    pytest.param("mapping", "T4_MAPPING_TRANSACTION", id="mapping"),
    pytest.param("t3", "T4_RECOVERY_TRANSACTION", id="t3"),
    pytest.param("missing", "T4_H7_CHECKPOINT", id="missing"),
    pytest.param("wrong", "T4_H7_COMPLETE", id="wrong"),
    pytest.param("bad", "T4_H7_REJECTED", id="bad"),
])
def test_stop_before_write(db, ctx, vectors, tmp_path, case, fault, reason):
    t4, gateway, call, current = original(db, ctx, vectors, tmp_path / case, case)
    view = t4.initialize(db)
    fill = current.callbacks[1]
    pending = fault in ("mapping", "wrong", "t3")
    mark = t4.receive(db, view.cursor, fill) if pending else view.cursor
    proof = t4.recovery
    if fault == "recover":
        assert db.execute("UPDATE oms_audit SET result=result WHERE seq=4").rowcount == 1
    elif fault == "mapping":
        assert db.execute("UPDATE oms_fact SET body=body WHERE kind='mapping'").rowcount == 1
    elif fault == "t3":
        proof = replace(proof, mapping_xid=proof.call_xid)
    elif fault == "missing":
        proof = replace(proof, rejected=None)
    elif fault == "wrong":
        proof = replace(proof, complete_digest=proof.rejected_digest)
    else:
        proof = replace(proof, rejected_digest=proof.complete_digest)
    changed = replace(t4, recovery=proof)
    before = q.durable_rows(db)
    with pytest.raises(HistoryError, match=f"^{reason}$"):
        if pending:
            settle(db, changed, mark)
        else:
            changed.receive(db, mark, fill)
    with connect(proof.database[3]) as reader:
        with pytest.raises(HistoryError, match=f"^{reason}$"):
            observe(reader, changed, mark)
        assert q.durable_rows(reader) == before
        assert reader.execute("SELECT received,applied FROM t4_control").fetchall() == [(int(pending), 0)]
        assert not reader.execute("SELECT * FROM t4_ack_slot").fetchall()
        frozen(reader, 10000, 0)
    scenarios._check_venue(gateway, call, case, current)


def test_s07_both_barriers(db, ctx, vectors, tmp_path):
    t4, gateway, call, current = original(db, ctx, vectors, tmp_path / "s07", "S07")
    proof, binding = t4.recovery, asdict(call.source.attempt)
    records = current.records
    proof.verify_barriers(records, binding)
    for i in (9, 10):
        # Change the copy, never the source. Exercise the per-position guard itself.
        changed = list(records)
        changed[i] = dict(records[i], content=dict(records[i]["content"], revision=5))
        for bad in (changed, records[:i] + records[i + 1:]):
            with pytest.raises(HistoryError, match="^T4_H7_BARRIER$"):
                proof.verify_barriers(bad, binding)
    scenarios._check_venue(gateway, call, "S07", current)


def test_direct_frozen_still_held(db, ctx, vectors, tmp_path):
    with matched(db, ctx, vectors, tmp_path / "direct", 1) as (t4, view, source, fill):
        with store.locked(db, "FREEZE") as tx:
            tx.state["frozen"] = True
        before = q.durable_rows(db)
        with pytest.raises(HistoryError, match="^T4_HOLD$"):
            t4.receive(db, view.cursor, fill)
        assert q.durable_rows(db) == before and q.counts(db) == (0, 0, 0)
        assert q.committed(db, t4.origin.attempt).state["reserved"] == 10000


def test_s08_unbound_callback(db, ctx, vectors, tmp_path):
    t4, gateway, call, cut = original(db, ctx, vectors, tmp_path / "s08", "S08")
    view = t4.initialize(db)
    before = q.durable_rows(db)
    with pytest.raises(HistoryError, match="^T4_CALLBACK$"):
        t4.receive(db, view.cursor, replace(cut.callbacks[1], callback_id="other"))
    assert q.durable_rows(db) == before
    frozen(db, 10000, 0)
    scenarios._check_venue(gateway, call, "S08", cut)
