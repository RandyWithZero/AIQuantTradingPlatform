"""One I, one E1. Stop the actual joint T4 writer on either side of COMMIT."""

import json
import os
import signal
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from uuid import uuid4

import pytest

from backend.core.contracts import digest
from backend.oms import store
from backend.oms.qa03 import observe, settle
from backend.risk.model import Keys
from backend.simulator.source import _transaction
from tests.acceptance.simulator import qa03_s05 as recovery
from tests.acceptance.simulator import qa03_s06 as workers
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_confirmation import Confirmations
from tests.acceptance.simulator.qa03_consumption_ack import _return_after_exit
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.core.qa03_ack import financial_rows, slots
from tests.oms.conftest import connect
from tests.risk.conftest import ctx, vectors  # noqa: F401


@dataclass(frozen=True)
class Written:
    process: int
    backend: int
    xid: str | None
    rows: tuple


def _tables(db):
    return db.execute("""
        SELECT 't4_control'::regclass::oid, 't4_inbox'::regclass::oid,
               't4_receipt'::regclass::oid, 't4_batch'::regclass::oid, 't4_ack_slot'::regclass::oid
    """).fetchone()


def _empty_receiver(t4, pending):
    # Read both existing files without enrolling again. The normal receiver
    # read requires a claimed slot, which would already be too late here.
    with _transaction(t4.root / "consumption", "ro") as db:
        assert not db.execute("SELECT n FROM receipts").fetchall()
        assert db.execute("SELECT binding,n,tip FROM guard.head").fetchall() == [
            (pending.binding, 0, digest([]))]


def _booked(db, t4, pending):
    """Pin the actual D1 decision, batch, spend, audit and physical owners."""
    row, = db.execute("""
        SELECT r.xmin::text,b.xmin::text,s.xmin::text,a.xmin::text,r.audit,s.body
        FROM t4_receipt r JOIN t4_batch b USING(n)
        JOIN oms_fact s ON s.kind='qa03_spend' AND s.identity=b.execution_id
        JOIN oms_audit a ON a.seq=%s+1 AND a.action='T4' AND a.result='BOOKED'
        WHERE r.n=1 AND b.transaction_id=%s AND b.execution_id=%s
    """, (t4.oms_anchor[0], pending.operation_id, t4.execution_id)).fetchall()
    assert len(set(row[:4])) == 1 and q.counts(db) == (1, 1, 0)
    audit, spend = row[4:]
    ticket = t4.origin.attempt
    assert audit["transaction_id"] == pending.operation_id and audit["result"] == "BOOKED"
    assert q.economics(audit["before"]) == (1000, 0, 100, 0)
    assert q.economics(audit["after"]) == (900, 10, 0, 1)
    assert spend == dict(n=1, ref=ticket.ref, attempt_id=ticket.attempt_id,
                         reservation_id=ticket.reservation_id, transaction_id=pending.operation_id,
                         execution_id=t4.execution_id, shares=10, debit_cents=10000,
                         credit_cents=10000, consumed_cents=10000)
    return row


def _unclaimed(db, t4, pending):
    row = _booked(db, t4, pending)
    assert slots(db) == [(1, pending.operation_id, None, row[0])]
    assert db.execute("SELECT xmin::text,binding,received,applied FROM t4_control").fetchall() == [
        (row[0], pending.binding, 1, 1)]
    assert db.execute("SELECT xmin::text,state->>'status',state->'reserved' FROM oms_control").fetchall() == [
        (row[0], "FILLED", 0)]
    return row[0]


class CommitGate:
    """Observe the actual outermost transaction after store.locked flushed all writes."""

    def __init__(self, db, pipe, t4, pending):
        self.db, self.pipe, self.t4, self.pending = db, pipe, t4, pending

    def __getattr__(self, name):
        return getattr(self.db, name)

    @contextmanager
    def transaction(self):
        with self.db.transaction():
            yield
            pid, xid = self.db.execute(
                "SELECT pg_backend_pid(),pg_current_xact_id_if_assigned()::text").fetchone()
            assert _unclaimed(self.db, self.t4, self.pending) == str(int(xid) & 0xffffffff)
            self.pipe.send(Written(os.getpid(), pid, xid, financial_rows(self.db)))
            if self.pipe.recv() != "COMMIT":
                raise RuntimeError("T4_COMMIT_NOT_AUTHORIZED")


def _writer(pipe, schema, tables, t4, pending):
    with pipe, connect(schema) as db:
        assert _tables(db) == tables
        t4 = replace(t4, resolve=q.SESSIONS.get)
        settle(CommitGate(db, pipe, t4, pending), t4, pending)
        store._idle(db)
        pipe.send(("COMMITTED", workers._session(db)))
        # The parent cannot get a settlement result or enter confirm() yet.
        pipe.recv()
        raise RuntimeError("H6_NOT_KILLED")


def _crash(origin, tables, stage, t4, pending, before):
    with workers._worker(_writer, origin.schema, tables, replace(t4, resolve=None), pending) as (pipe, child):
        mark = q.receive(pipe)
        assert type(mark) is Written and mark.process == child.pid and child.is_alive()
        with connect(origin.schema) as reader:
            assert recovery._database(reader) == origin.database and _tables(reader) == tables
            session = recovery._locked_session(reader, origin, mark.backend, mark.xid)
            assert financial_rows(reader) == before and not slots(reader)
            if stage == "H6":
                pipe.send("COMMIT")
                assert q.receive(pipe) == ("COMMITTED", session)
                assert recovery._status(reader, mark.xid) == "committed"
                assert financial_rows(reader) == mark.rows
                assert _unclaimed(reader, t4, pending) == str(int(mark.xid) & 0xffffffff)
            else:
                assert stage == "H5" and recovery._status(reader, mark.xid) == "in progress"
            _empty_receiver(t4, pending)
        assert child.is_alive()
        child.kill()
        child.join(30)
        assert child.exitcode == -signal.SIGKILL
        q.emit(stage, pid=child.pid, session=asdict(session), xid=mark.xid,
               pending=asdict(pending), exitcode=child.exitcode, ack_claims=0)
        recovery._await_exit(origin, mark, session, stage=stage)
    return mark


def _boundary(db, origin, tables, stage, t4, pending, before, mark):
    """Check in the parent before restart and on a fresh connection in the new process."""
    assert recovery._database(db) == origin.database and _tables(db) == tables
    if not mark.xid:
        raise ValueError("MISSING_T4_XID")
    if not pending.operation_id:
        raise ValueError("MISSING_D1_OPERATION")
    status = recovery._status(db, mark.xid)
    assert recovery._status(db, str(pending.intake_xids[0])) == "committed"
    assert stage in ("H5", "H6")
    if stage == "H5":
        assert status == "aborted" and financial_rows(db) == before and not slots(db)
        view = observe(db, t4, pending)
        assert view.posting is None and not view.receipts and q.counts(db) == (0, 0, 0)
        assert q.economics(view.account) == (1000, 0, 100, 0)
    else:
        assert status == "committed" and financial_rows(db) == mark.rows
        assert _unclaimed(db, t4, pending) == str(int(mark.xid) & 0xffffffff)
        view = observe(db, t4, replace(pending, applied=1))
        assert q.economics(view.account) == (900, 10, 0, 1)
    _empty_receiver(t4, pending)
    q.emit(stage + "_READ", pid=os.getpid(), xid=mark.xid, status=status,
           cursor=asdict(view.cursor), account=view.account, counts=q.counts(db))
    return view


def _restart(pipe, origin, tables, stage, t4, pending, before, mark):
    with pipe, connect(origin.schema) as db:
        t4 = replace(t4, resolve=q.SESSIONS.get)
        assert os.getpid() != mark.process and workers._session(db).pid != mark.backend
        view = _boundary(db, origin, tables, stage, t4, pending, before, mark)
        if stage == "H5":
            view = settle(db, t4, pending)
        assert view.cursor == replace(pending, applied=1)
        pipe.send((os.getpid(), _unclaimed(db, t4, pending)))


class RestartFlow(Confirmations):
    """Parent owns the intake marks and gates every replay on the actual ACK."""

    def __init__(self, origin, stage, omit):
        super().__init__(origin.schema, _return_after_exit)
        self.origin, self.stage, self.omit = origin, stage, omit
        self.booked = self.tables = None
        self.started = False

    def retain(self, pending):
        super().retain(pending)
        with self.connect() as reader:
            assert recovery._database(reader) == self.origin.database
            view = observe(reader, self.t4, pending)
            assert len(slots(reader)) == pending.applied
            if pending.received == 1:
                assert q.economics(view.account) == (1000, 0, 100, 0)
                assert q.counts(reader) == (0, 0, 0) and not view.receipts
                self.tables = _tables(reader)
                self.before = financial_rows(reader)
                _empty_receiver(self.t4, pending)
            else:
                assert _tables(reader) == self.tables
                assert _booked(reader, self.t4, self.pending[0]) == self.booked
                assert view.account == self.booked[4]["after"]

    def restart(self, schema, t4, pending):
        assert schema == self.schema and t4 is self.t4 and self.pending == (pending,)
        assert not self.started and not self.attempts and not self.kept
        args = self.origin, self.tables, self.stage
        mark = _crash(*args, t4, pending, self.before)
        assert not self.attempts and not self.kept
        # Omit only the handoff. Never reconstruct it from the rows under review.
        if self.omit == "xid":
            mark = replace(mark, xid=None)
        if self.omit == "operation":
            pending = replace(pending, operation_id=None)
        with self.connect() as reader:
            _boundary(reader, *args, t4, pending, self.before, mark)
        self.started = True
        with workers._worker(_restart, *args, replace(t4, resolve=None), pending,
                             self.before, mark) as (pipe, child):
            pid, owner = q.receive(pipe)
            child.join(30)
            assert pid == child.pid and child.exitcode == 0
        with self.connect() as reader:
            assert recovery._database(reader) == self.origin.database and _tables(reader) == self.tables
            view = observe(reader, t4, replace(pending, applied=1))
            assert _unclaimed(reader, t4, pending) == owner
            assert (owner == str(int(mark.xid) & 0xffffffff)) is (self.stage == "H6")
            if self.stage == "H6":
                assert financial_rows(reader) == mark.rows
            self.booked = _booked(reader, t4, pending)
            _empty_receiver(t4, pending)
        return view

    def confirm(self, audit):
        assert self.started and self.booked is not None
        with self.connect() as reader:
            assert recovery._database(reader) == self.origin.database and _tables(reader) == self.tables
            assert _booked(reader, self.t4, self.pending[0]) == self.booked
            if len(self.pending) == 1:
                assert not self.attempts and not self.kept
                _unclaimed(reader, self.t4, self.pending[0])
                _empty_receiver(self.t4, self.pending[0])
            rows = financial_rows(reader)
        super().confirm(audit)
        self.require_prefix(len(self.pending))
        with self.connect() as reader:
            assert financial_rows(reader) == rows


def _run(db, ctx, vectors, root, case, *, omit=None):
    data = q.INPUT.read_bytes()
    assert sha256(data).hexdigest() == q.CHECKSUM
    qa = json.loads(data)
    scenario, = (s for s in qa["scenarios"] if s["id"] == case)
    assert scenario["input"] == qa["executions"]["E1"]["order_alias"] == "I"
    assert scenario["oracle"] == "filled_once"
    stage, count, actions = {
        "S09": ("H5", 2, ["submit", "E1_crash_H5", "assert_atomic_rollback", "restart",
                          "recover_original_receipt", "E1"]),
        "S10": ("H6", 3, ["submit", "E1_crash_H6", "restart", "E1", "E1"]),
    }[case]
    assert scenario["actions"] == actions
    assert not ctx.portfolio.outstanding
    assert (ctx.portfolio.cash_cents, ctx.portfolio.shares, ctx.portfolio.reserved_cents) == (100000, 0, 0)
    raw, ctx = q.project(qa, ctx, vectors)
    database = recovery._database(db)
    origin = recovery.Origin(database[3], database, recovery._empty(db, root), raw,
                             Keys(*(str(uuid4()) for _ in range(4))))
    q.emit(case, fixture=q.CHECKSUM, actions=actions, database=database, keys=asdict(origin.keys))
    flow = RestartFlow(origin, stage, omit)
    plan = q.issue(db, raw, ctx, origin.keys)
    args = db, root, qa, ctx, raw, origin.keys, plan, count, flow
    if omit is None:
        q.complete(*args, restart=flow.restart)
        flow.require_prefix(count)
        return
    with pytest.raises(ValueError) as error:
        q.complete(*args, restart=flow.restart)
    assert error.value.args == ({"xid": "MISSING_T4_XID", "operation": "MISSING_D1_OPERATION"}[omit],)
    assert not flow.started and len(flow.pending) == 1 and not flow.kept and not flow.attempts
    with flow.connect() as reader:
        assert reader.execute("SELECT received,applied FROM t4_control").fetchall() == [(1, int(stage == "H6"))]
        if stage == "H5":
            assert financial_rows(reader) == flow.before and not slots(reader)
        else:
            _unclaimed(reader, flow.t4, flow.pending[0])
        _empty_receiver(flow.t4, flow.pending[0])


def test_s09_h5_original_head(db, ctx, vectors, tmp_path):
    _run(db, ctx, vectors, tmp_path / "s09", "S09")


def test_s10_h6_original_decision(db, ctx, vectors, tmp_path):
    _run(db, ctx, vectors, tmp_path / "s10", "S10")


def test_s09_missing_rollback_xid(db, ctx, vectors, tmp_path):
    _run(db, ctx, vectors, tmp_path / "s09-missing", "S09", omit="xid")


def test_s10_missing_operation(db, ctx, vectors, tmp_path):
    _run(db, ctx, vectors, tmp_path / "s10-missing", "S10", omit="operation")
