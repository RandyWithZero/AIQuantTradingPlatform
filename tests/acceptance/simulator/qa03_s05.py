"""S05 only. One approved empty Ops database, one H1 writer and one restart."""

import json
import os
import signal
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from hashlib import sha256
from multiprocessing import get_context
from time import monotonic, sleep
from uuid import uuid4

import pytest

from backend.core.contracts import SCOPE, digest
from backend.data import outbox
from backend.oms import store
from backend.risk.model import Exposure, Keys
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_confirmation import Confirmations
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.oms.conftest import connect
from tests.risk.conftest import ctx, vectors  # noqa: F401


@dataclass(frozen=True)
class Origin:
    schema: str
    database: tuple
    control: tuple
    raw: bytes
    keys: Keys


@dataclass(frozen=True)
class H1:
    process: int
    backend: int
    xid: str | None
    originals: dict
    binding: str
    reserve: dict
    state: dict
    work: tuple


@dataclass(frozen=True)
class Backend:
    datid: int
    pid: int
    backend_start: datetime | None

    def verify(self, database, pid):
        if (type(self.datid) is not int or self.datid != database[1]
                or type(self.pid) is not int or self.pid != pid
                or type(self.backend_start) is not datetime or self.backend_start.tzinfo is None):
            raise ValueError("S05_BACKEND_IDENTITY_UNKNOWN")


def _database(db):
    return db.execute("""
        SELECT current_database(), oid, pg_postmaster_start_time()::text, current_schema(),
               'oms_control'::regclass::oid, 'oms_fact'::regclass::oid, 'oms_audit'::regclass::oid,
               'data01.intake'::regclass::oid, 'data01.event_key'::regclass::oid,
               'data01.delivery'::regclass::oid, 'data01.quote'::regclass::oid,
               'data01.outbox'::regclass::oid, 'data01.inbox'::regclass::oid
        FROM pg_database WHERE datname=current_database()
    """).fetchone()


def _empty(db, root):
    (row,) = db.execute("SELECT xmin::text,* FROM oms_control").fetchall()
    state = dict(status="EMPTY", frozen=False, since=None, lease=None, reserved=0,
                 last_time=None, watermark=0, deliveries=0)
    assert q.wire(row[1:]) == q.wire((*SCOPE, state, 0, digest([state, {}]), False))
    for relation in ("oms_fact", "oms_audit", "data01.quote", "data01.intake", "data01.event_key",
                     "data01.delivery", "data01.inbox", "data01.outbox"):
        assert not db.execute(f"SELECT 1 FROM {relation} LIMIT 1").fetchall(), relation
    _no_dispatch(db, root)
    return row


def _no_dispatch(db, root):
    assert not root.exists()
    assert db.execute("""
        SELECT to_regclass('t4_control'), to_regclass('t4_inbox'), to_regclass('t4_receipt'),
               to_regclass('t4_batch'), to_regclass('t4_ack_slot')
    """).fetchone() == (None,) * 5


def _written(db, origin, ctx):
    """Inside the actual outer T1, after store.locked flushed facts, audit and control."""
    pid, xid = db.execute("SELECT pg_backend_pid(), pg_current_xact_id_if_assigned()::text").fetchone()
    return H1(os.getpid(), pid, xid, *_pending(db, origin, ctx, xid))


def _pending(db, origin, ctx, xid):
    assert _database(db) == origin.database
    low = str(int(xid) & 0xffffffff)
    for table, size in (("oms_control", 1), ("oms_fact", 3), ("oms_audit", 1),
                        ("data01.quote", 1), ("data01.intake", 1), ("data01.event_key", 2)):
        assert db.execute(f"SELECT xmin::text FROM {table}").fetchall() == [(low,)] * size
    tx = store.committed(db)
    pending = dict(origin.control[3], status="PENDING", reserved=10000, lease=asdict(q.LEASE))
    assert tx.revision == 1 and q.wire(tx.state) == q.wire(pending)
    assert db.execute("SELECT seq,action,result,before_hash FROM oms_audit").fetchall() == [
        (1, "T1", "OK", origin.control[5])]
    original = tx.get("originals")
    keys = origin.keys
    intent = json.loads(origin.raw)
    ref = intent["payload"]["intent_id"]
    decision, grant = json.loads(original["decision"]), json.loads(original["issuance"])
    assert original["intent"].encode() == origin.raw and original["fixture"] == q.CHECKSUM
    assert original["signal"].encode() == ctx.signal and original["evidence"].encode() == ctx.evidence
    assert decision["event_id"] == keys.event_id and decision["payload"]["decision_id"] == keys.decision_id
    outbox.validate_binding(intent, decision, grant, ctx.now)
    hold = Exposure(SCOPE, ref, keys.reservation_id, "SYNTH", "USD", "READY", 10, 1000, 10000)
    assert q.wire(tx.get("reserve")) == q.wire(asdict(hold))
    assert tx.get("binding") == digest(dict(issuer="RISK", intent=intent, signal=json.loads(ctx.signal),
                                            evidence=json.loads(ctx.evidence), mandate=asdict(ctx.mandate),
                                            decision=decision, issuance=grant, reservation=asdict(hold)))
    assert db.execute("SELECT intent,decision,issuance,issuance_hash FROM data01.intake").fetchall() == [
        (intent, decision, grant, digest(grant))]
    assert set(db.execute("SELECT event_id::text,intent_id::text FROM data01.event_key")) == {
        (intent["event_id"], ref), (keys.event_id, ref)}
    (work,) = db.execute("SELECT * FROM data01.outbox").fetchall()
    work = tuple(map(str, work))
    assert work == (*SCOPE, ref, ref, keys.event_id, keys.authorization_id, keys.reservation_id, digest(grant))
    assert grant["authorization_id"] == keys.authorization_id and grant["reservation_id"] == keys.reservation_id
    assert not db.execute("SELECT 1 FROM data01.delivery").fetchall()
    return original, tx.get("binding"), tx.get("reserve"), tx.state, work


class _RollbackOnly(Exception):
    """Negative control. End T1 while keeping its actual connection open."""


class StopBeforeCommit:
    """Forward all operations to the real connection. Never allow T1 to return normally."""

    def __init__(self, db, pipe, origin, ctx):
        self.db, self.pipe, self.origin, self.ctx = db, pipe, origin, ctx

    def __getattr__(self, name):
        return getattr(self.db, name)

    @contextmanager
    def transaction(self):
        with self.db.transaction():
            yield
            self.pipe.send(_written(self.db, self.origin, self.ctx))
            # No message permits a commit. EOF also unwinds the transaction.
            if self.pipe.recv() == "ROLLBACK_ONLY":
                raise _RollbackOnly
            raise RuntimeError("H1_NOT_KILLED")


def _writer(pipe, origin, ctx, root):
    with pipe, connect(origin.schema) as db:
        def initial(tx):
            assert _database(db) == origin.database and _empty(db, root) == origin.control

        try:
            q.issue(StopBeforeCommit(db, pipe, origin, ctx), origin.raw, ctx, origin.keys,
                    locked_check=initial)
        except _RollbackOnly:
            pipe.send(("ROLLED_BACK", db.execute("SELECT pg_backend_pid()").fetchone()[0]))
            pipe.poll(30)  # Keep the session idle until the parent finishes the timeout check.


def _status(db, xid):
    if type(xid) is not str or not xid.isdecimal() or not 0 < int(xid) < 2**64:
        raise ValueError("S05_MISSING_H1_XID")
    return db.execute("SELECT pg_xact_status(%s::xid8)", (xid,)).fetchone()[0]


def _locked_session(db, origin, backend, xid):
    assert _status(db, xid) == "in progress"
    (lock,) = db.execute("""
        SELECT a.datid, a.pid, a.backend_start, l.transactionid::text
        FROM pg_locks l JOIN pg_stat_activity a USING (pid)
        WHERE l.pid=%s AND l.locktype='transactionid' AND l.mode='ExclusiveLock'
          AND l.granted AND a.datname=current_database() AND a.backend_xid=l.transactionid
    """, (backend,)).fetchall()
    assert lock[3] == str(int(xid) & 0xffffffff)
    session = Backend(*lock[:3])
    session.verify(origin.database, backend)
    return session


def _await_exit(origin, h1, session, *, stage="H1"):
    if session.backend_start is None:
        raise ValueError("S05_MISSING_BACKEND_START")
    session.verify(origin.database, h1.backend)
    deadline = monotonic() + 5
    with connect(origin.schema) as reader:
        assert reader.autocommit
        observer, = reader.execute("SELECT pg_backend_pid()").fetchone()
        assert observer != session.pid
        observations = 0
        while monotonic() < deadline:
            # pg_stat_activity is cached within a transaction. End it on every poll.
            with reader.transaction():
                reader.execute("SET TRANSACTION READ ONLY")
                assert _database(reader) == origin.database
                rows = reader.execute("""
                    SELECT datid, pid, backend_start FROM pg_stat_activity
                    WHERE pid IN (pg_backend_pid(), %s) ORDER BY (pid=pg_backend_pid()) DESC
                """, (session.pid,)).fetchall()
            # A missing observer or a masked/reused PID cannot establish absence.
            if not rows or len(rows) > 2:
                raise ValueError("S05_BACKEND_IDENTITY_UNKNOWN")
            Backend(*rows[0]).verify(origin.database, observer)
            if len(rows) == 1:
                if monotonic() >= deadline:
                    raise TimeoutError("S05_BACKEND_EXIT_UNPROVEN")
                q.emit(stage + "_BACKEND_GONE", observer=observer, session=asdict(session), xid=h1.xid)
                return
            current = Backend(*rows[1])
            current.verify(origin.database, session.pid)
            if current != session:
                raise ValueError("S05_BACKEND_IDENTITY_UNKNOWN")
            observations += 1
            sleep(0.05)
        if not observations:
            raise TimeoutError("S05_BACKEND_EXIT_UNPROVEN")
        q.emit(stage + "_BACKEND_PRESENT", observer=observer, session=asdict(session),
               xid=h1.xid, observations=observations)
        raise TimeoutError("S05_BACKEND_STILL_PRESENT")


def _crash(db, origin, ctx, root, *, hold_session=False, omit_start=False):
    spawn = get_context("spawn")
    parent, child = spawn.Pipe()
    writer = spawn.Process(target=_writer, args=(child, origin, ctx, root))
    writer.start()
    child.close()
    try:
        with parent:
            h1 = q.receive(parent)
            assert type(h1) is H1 and h1.process == writer.pid and writer.is_alive()
            assert h1.originals["intent"].encode() == origin.raw
            session = _locked_session(db, origin, h1.backend, h1.xid)
            q.emit("H1_LOCKED", session=asdict(session), xid=h1.xid)
            assert _empty(db, root) == origin.control
            # Retain the exact live handoff independently of the later status lookup.
            retained = q.wire(asdict(h1))
            assert writer.is_alive()
            if hold_session:
                parent.send("ROLLBACK_ONLY")
                assert q.receive(parent) == ("ROLLED_BACK", session.pid)
                _rollback(db, origin, h1, retained, root)
                assert writer.is_alive()
            else:
                writer.kill()
                writer.join(30)
                assert writer.exitcode == -signal.SIGKILL
                q.emit("H1", **asdict(h1), exitcode=writer.exitcode)
            if omit_start:
                session = replace(session, backend_start=None)
            _await_exit(origin, h1, session)
            assert not hold_session, "S05_EXPECTED_LIVE_BACKEND"
    finally:
        if writer.is_alive():
            writer.kill()
            writer.join()
    # Wait on the exact control row updated by H1 before taking a fresh snapshot.
    with db.transaction():
        store.committed(db)
    return h1, retained


def _rollback(db, origin, h1, retained, root):
    assert _database(db) == origin.database
    if h1.xid is None:
        raise ValueError("S05_MISSING_H1_XID")
    assert q.wire(asdict(h1)) == retained, "S05_CHANGED_HANDOFF"
    assert _status(db, h1.xid) == "aborted", "S05_ROLLBACK_UNPROVEN"
    assert _empty(db, root) == origin.control
    assert h1.originals["intent"].encode() == origin.raw


def _restart(pipe, origin, h1, retained, ctx, qa, root):
    with pipe, connect(origin.schema) as db:
        pid, = db.execute("SELECT pg_backend_pid()").fetchone()
        assert os.getpid() != h1.process and pid != h1.backend
        replay_xid = None

        def check(tx):
            nonlocal replay_xid
            assert tx.db is db and replay_xid is None
            _rollback(tx.db, origin, h1, retained, root)
            replay_xid, = db.execute("SELECT pg_current_xact_id()::text").fetchone()
            assert replay_xid != h1.xid
            q.emit("RESTART", process=os.getpid(), backend=pid, aborted=h1.xid, replay=replay_xid)

        plan = q.issue(db, origin.raw, ctx, origin.keys, locked_check=check)
        assert _status(db, replay_xid) == "committed"
        assert db.execute("SELECT xmin::text FROM data01.intake").fetchall() == [
            (str(int(replay_xid) & 0xffffffff),)]
        assert q.originals(ctx, origin.raw, plan) == h1.originals and plan.binding_hash == h1.binding
        assert q.wire(asdict(plan.reservation)) == q.wire(h1.reserve)
        (work,) = db.execute("SELECT * FROM data01.outbox").fetchall()
        assert tuple(map(str, work)) == h1.work
        q.complete(db, root, qa, ctx, origin.raw, origin.keys, plan, 1, Confirmations(origin.schema))
        pipe.send((os.getpid(), pid))


def _exercise(db, ctx, vectors, root, *, omit_xid=False, hold_session=False, omit_start=False):
    data = q.INPUT.read_bytes()
    assert sha256(data).hexdigest() == q.CHECKSUM
    qa = json.loads(data)
    scenario, = (s for s in qa["scenarios"] if s["id"] == "S05")
    assert scenario["actions"] == ["crash_H1", "assert_atomic_rollback", "restart", "replay", "E1"]
    assert scenario["input"] == qa["executions"]["E1"]["order_alias"] == "I"
    assert scenario["oracle"] == "filled_once"
    assert qa["initial_state"]["cash"] == "1000.00" and qa["initial_state"]["positions"] == {"SYNTH": "0"}
    assert not ctx.portfolio.outstanding
    assert (ctx.portfolio.cash_cents, ctx.portfolio.shares, ctx.portfolio.reserved_cents) == (100000, 0, 0)
    raw, ctx = q.project(qa, ctx, vectors)
    database = _database(db)
    origin = Origin(database[3], database, _empty(db, root), raw, Keys(*(str(uuid4()) for _ in range(4))))
    q.emit("S05", fixture=q.CHECKSUM, scenario=scenario, initial=qa["initial_state"], origin=asdict(origin))
    h1, retained = _crash(db, origin, ctx, root, hold_session=hold_session, omit_start=omit_start)
    if omit_xid:
        h1 = replace(h1, xid=None)
    with connect(origin.schema) as reader, reader.transaction():
        reader.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        _rollback(reader, origin, h1, retained, root)
    q.emit("ROLLBACK", aborted=h1.xid, control=origin.control, cash_cents=ctx.portfolio.cash_cents,
           shares=ctx.portfolio.shares, reserved=origin.control[3]["reserved"])

    spawn = get_context("spawn")
    parent, child = spawn.Pipe(duplex=False)
    restart = spawn.Process(target=_restart, args=(child, origin, h1, retained, ctx, qa, root))
    restart.start()
    child.close()
    try:
        with parent:
            assert parent.poll(180), "S05_RESTART_UNKNOWN"
            process, backend = parent.recv()
            restart.join(30)
            assert restart.exitcode == 0 and process == restart.pid and backend != h1.backend
    finally:
        if restart.is_alive():
            restart.terminate()
            restart.join()
    assert _database(db) == database and _status(db, h1.xid) == "aborted"
    assert q.counts(db) == (1, 1, 0)


def test_s05_h1_rollback_restart_replay(db, ctx, vectors, tmp_path):
    _exercise(db, ctx, vectors, tmp_path / "s05")


def test_s05_missing_xid_blocks_replay(db, ctx, vectors, tmp_path):
    root = tmp_path / "s05-no-xid"
    initial = _empty(db, root)
    with pytest.raises(ValueError) as caught:
        _exercise(db, ctx, vectors, root, omit_xid=True)
    assert str(caught.value) == "S05_MISSING_H1_XID"
    assert _empty(db, root) == initial


def test_s05_live_backend_blocks_replay(db, ctx, vectors, tmp_path):
    root = tmp_path / "s05-live-backend"
    initial = _empty(db, root)
    with pytest.raises(TimeoutError) as caught:
        _exercise(db, ctx, vectors, root, hold_session=True)
    assert str(caught.value) == "S05_BACKEND_STILL_PRESENT"
    assert _empty(db, root) == initial


def test_s05_missing_backend_start_blocks_replay(db, ctx, vectors, tmp_path):
    root = tmp_path / "s05-no-backend-start"
    initial = _empty(db, root)
    with pytest.raises(ValueError) as caught:
        _exercise(db, ctx, vectors, root, omit_start=True)
    assert str(caught.value) == "S05_MISSING_BACKEND_START"
    assert _empty(db, root) == initial
