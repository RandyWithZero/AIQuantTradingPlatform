"""S06. One committed H2, two notifications of its outbox row, one E1."""

import json
import os
import signal
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from multiprocessing import get_context
from uuid import uuid4

from backend.core.contracts import SCOPE
from backend.data import outbox
from backend.oms import store
from backend.risk.model import Keys, Plan
from tests.acceptance.simulator import qa03_s05 as recovery
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_confirmation import Confirmations
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.oms.conftest import connect
from tests.risk.conftest import ctx, vectors  # noqa: F401


@dataclass(frozen=True)
class H2:
    process: int
    backend: int
    xid: str
    plan: Plan
    work: tuple


@dataclass(frozen=True)
class Delivery:
    serial: int
    original: tuple  # T1 xid8 and its eight-column outbox row
    session: recovery.Backend
    xid: str
    returned: tuple  # () means missing evidence, (None,) is an actual return


class PreclaimRejected(ValueError):
    pass


@contextmanager
def _worker(target, *args):
    spawn = get_context("spawn")
    parent, child = spawn.Pipe()
    process = spawn.Process(target=target, args=(child, *args))
    process.start()
    child.close()
    try:
        with parent:
            yield parent, process
    finally:
        if process.is_alive():
            process.kill()
            process.join()


def _session(db):
    (row,) = db.execute("""
        SELECT datid, pid, backend_start FROM pg_stat_activity WHERE pid=pg_backend_pid()
    """).fetchall()
    return recovery.Backend(*row)


def _xid(db):
    return db.execute("SELECT pg_current_xact_id()::text").fetchone()[0]


def _writer(pipe, origin, ctx, root):
    with pipe, connect(origin.schema) as db:
        def locked(tx):
            assert tx.db is db and recovery._database(db) == origin.database
            assert recovery._empty(db, root) == origin.control
            pipe.send((_session(db), _xid(db)))
            assert q.receive(pipe) == "COMMIT_T1"

        plan = q.commit_intent(db, origin.raw, ctx, origin.keys, locked_check=locked)
        pipe.send(plan)
        # No RECEIVE, CLAIM or source startup in this process.
        pipe.recv()
        raise RuntimeError("S06_H2_NOT_KILLED")


def _pending(db, origin, ctx, root, xid, plan):
    assert recovery._status(db, xid) == "committed"
    originals, binding, reserve, _, work = recovery._pending(db, origin, ctx, xid)
    assert originals == q.originals(ctx, origin.raw, plan) and binding == plan.binding_hash
    assert q.wire(reserve) == q.wire(asdict(plan.reservation))
    assert list(map(str, outbox.pending(db, SCOPE))) == [plan.reservation.intent_id]
    recovery._no_dispatch(db, root)
    return work


def _crash(db, origin, ctx, root):
    with _worker(_writer, origin, ctx, root) as (pipe, writer):
        session, xid = q.receive(pipe)
        assert recovery._locked_session(db, origin, session.pid, xid) == session
        pipe.send("COMMIT_T1")
        plan = q.receive(pipe)
        with db.transaction():
            work = _pending(db, origin, ctx, root, xid, plan)
            assert db.execute("""
                SELECT datid,pid,backend_start FROM pg_stat_activity
                WHERE pid=%s AND backend_xid IS NULL
            """, (session.pid,)).fetchall() == [(session.datid, session.pid, session.backend_start)]
        h2 = H2(writer.pid, session.pid, xid, plan, work)
        q.emit("H2_COMMITTED", session=asdict(session), **asdict(h2))
        assert writer.is_alive()
        writer.kill()
        writer.join(30)
        assert writer.exitcode == -signal.SIGKILL
        recovery._await_exit(origin, h2, session, stage="H2")
    with connect(origin.schema) as reader, reader.transaction():
        assert _pending(reader, origin, ctx, root, xid, plan) == h2.work
    return h2


def _ready(db, origin, ctx, root, h2, received):
    """Lock and check both durable owners before any claim, also after a refused claim."""
    assert recovery._database(db) == origin.database
    recovery._no_dispatch(db, root)
    tx = store.committed(db)
    q.verify_work(tx, ctx, origin.raw, h2.plan)
    assert tx.revision == 2 and set(tx.facts) == {"originals", "binding", "reserve", "work"}
    assert all(tuple(rows) == ("one",) for rows in tx.facts.values())
    assert q.wire(tx.state) == q.wire(dict(origin.control[3], status="READY", reserved=10000,
                                          lease=asdict(q.LEASE)))
    assert all(recovery._status(db, x) == "committed" for x in (h2.xid, received))
    t1, first = (str(int(x) & 0xffffffff) for x in (h2.xid, received))
    assert t1 != first
    assert db.execute("SELECT seq,action,result,xmin::text FROM oms_audit ORDER BY seq").fetchall() == [
        (1, "T1", "OK", t1), (2, "RECEIVE", "OK", first)]
    assert dict(db.execute("SELECT kind,xmin::text FROM oms_fact")) == dict(
        originals=t1, binding=t1, reserve=t1, work=first)
    for table, owner, count in (("data01.intake", t1, 1), ("data01.event_key", t1, 2),
                                ("data01.quote", t1, 1), ("data01.delivery", first, 1),
                                ("oms_control", first, 1)):
        assert db.execute(f"SELECT xmin::text FROM {table}").fetchall() == [(owner,)] * count
    (row,) = db.execute("SELECT * FROM data01.outbox").fetchall()
    assert tuple(map(str, row)) == h2.work


@contextmanager
def _duplicate(db):
    # A duplicate must not append another OMS audit or advance the control revision.
    with db.transaction():
        assert db.execute("SELECT environment,account_id FROM oms_control FOR UPDATE").fetchall() == [SCOPE]
        yield
        assert db.execute("SHOW track_counts").fetchone() == ("on",)
        assert db.execute("""
            SELECT count(*) FILTER (WHERE relid='data01.delivery'::regclass),
                   sum(n_tup_ins), sum(n_tup_upd), sum(n_tup_del)
            FROM pg_stat_xact_user_tables
        """).fetchone() == (1, 0, 0, 0)


def _deliver(db, pipe, origin, ctx, root, h2, prior, source):
    serial, original = source
    assert type(serial) is int and serial == len(prior) + 1 and original == (h2.xid, h2.work)
    with (store.locked(db, "RECEIVE") if not prior else _duplicate(db)) as tx:
        session, xid = _session(db), _xid(db)
        if not prior:
            assert _pending(db, origin, ctx, root, h2.xid, h2.plan) == h2.work
            answer = q.receive_work(tx, origin.raw, ctx, origin.keys, h2.plan)
            assert type(answer) is tuple
        else:
            _ready(db, origin, ctx, root, h2, prior[0].xid)
            answer = outbox.receive(db, SCOPE, h2.work[2])
            assert answer is None
        returned = (None,) if answer is None else (q.wire(answer),)
        actual = Delivery(serial, original, session, xid, returned)
        pipe.send(actual)
        assert q.receive(pipe) == ("COMMIT", serial, xid)
    pipe.send(("COMMITTED", serial, xid))
    return actual


def _preclaim(tx, origin, ctx, root, h2, session, actual, links):
    db = tx.db
    if len(actual) != 2 or len(links) != 2:
        raise PreclaimRejected("S06_MISSING_DELIVERY")
    expected = q.wire((json.loads(origin.raw), json.loads(h2.plan.decision), json.loads(h2.plan.issuance)))
    assert _session(db) == session
    seen = {h2.xid, _xid(db)}
    assert len(seen) == 2
    for n, (call, link) in enumerate(zip(actual, links, strict=True), 1):
        assert type(link) is type(call) is Delivery
        if not (type(link.serial) is type(call.serial) is int and link.serial == call.serial == n):
            raise PreclaimRejected("S06_WRONG_SERIAL")
        assert link.original == call.original == (h2.xid, h2.work)
        if link.session != session or call.session != session or link.xid != call.xid or call.xid in seen:
            raise PreclaimRejected("S06_WRONG_TRANSACTION")
        seen.add(call.xid)
        assert recovery._status(db, call.xid) == "committed"
        if (type(link.returned) is not tuple or link.returned != call.returned
                or call.returned != ((expected,) if n == 1 else (None,))):
            raise PreclaimRejected("S06_WRONG_RETURN")
    _ready(db, origin, ctx, root, h2, actual[0].xid)
    q.emit("S06_PRECLAIM", deliveries=[asdict(row) for row in actual])


def _restart(pipe, origin, ctx, root, h2, qa):
    with pipe, connect(origin.schema) as db:
        session = _session(db)
        assert os.getpid() != h2.process and session.pid != h2.backend
        with db.transaction():
            assert _pending(db, origin, ctx, root, h2.xid, h2.plan) == h2.work
        pipe.send((os.getpid(), session))
        actual = ()
        while True:
            command, data = q.receive(pipe)
            if command == "SEAL":
                links = data
                break
            assert command == "NOTIFY" and len(actual) < 2
            actual += (_deliver(db, pipe, origin, ctx, root, h2, actual, data),)

        def check(tx):
            _preclaim(tx, origin, ctx, root, h2, session, actual, links)

        try:
            q.complete(db, root, qa, ctx, origin.raw, origin.keys, h2.plan, 1,
                       Confirmations(origin.schema), before_claim=check)
        except PreclaimRejected as error:
            pipe.send(str(error))
        else:
            pipe.send("FILLED")


def _exercise(db, ctx, vectors, root, fault=None):
    data = q.INPUT.read_bytes()
    assert sha256(data).hexdigest() == q.CHECKSUM
    qa = json.loads(data)
    scenario, = (s for s in qa["scenarios"] if s["id"] == "S06")
    assert scenario["actions"] == ["crash_H2", "restart", "redeliver_outbox_twice", "E1"]
    assert scenario["input"] == qa["executions"]["E1"]["order_alias"] == "I"
    assert scenario["oracle"] == "filled_once"
    assert qa["initial_state"]["cash"] == "1000.00" and qa["initial_state"]["positions"] == {"SYNTH": "0"}
    assert not ctx.portfolio.outstanding
    assert (ctx.portfolio.cash_cents, ctx.portfolio.shares, ctx.portfolio.reserved_cents) == (100000, 0, 0)
    raw, ctx = q.project(qa, ctx, vectors)
    database = recovery._database(db)
    origin = recovery.Origin(database[3], database, recovery._empty(db, root), raw,
                             Keys(*(str(uuid4()) for _ in range(4))))
    q.emit("S06", scenario=scenario, fixture=q.CHECKSUM, initial=qa["initial_state"], origin=asdict(origin))
    h2 = _crash(db, origin, ctx, root)
    with _worker(_restart, origin, ctx, root, h2, qa) as (pipe, restart):
        process, session = q.receive(pipe)
        assert process == restart.pid and process != h2.process
        session.verify(database, session.pid)
        q.emit("S06_RESTART", process=process, session=asdict(session), original=h2.xid)
        links = ()
        for serial in ((1,) if fault == "missing" else (1, 2)):
            source = (serial, (h2.xid, h2.work))
            q.emit("S06_SOURCE", serial=serial, original=source[1], process=process)
            pipe.send(("NOTIFY", source))
            row = q.receive(pipe)
            assert type(row) is Delivery and (row.serial, row.original) == source
            observed = recovery._locked_session(db, origin, session.pid, row.xid)
            assert observed == row.session == session
            link = Delivery(*source, observed, row.xid, row.returned)
            pipe.send(("COMMIT", serial, row.xid))
            assert q.receive(pipe) == ("COMMITTED", serial, row.xid)
            assert recovery._status(db, row.xid) == "committed"
            links += (link,)
            with db.transaction():
                _ready(db, origin, ctx, root, h2, links[0].xid)
            q.emit("S06_COMMITTED", **asdict(link))

        # Change only the evidence supplied to the gate, never the two real returns.
        sealed = links
        if fault == "swapped":
            sealed = (replace(links[0], xid=links[1].xid), replace(links[1], xid=links[0].xid))
        elif fault == "serial":
            sealed = (replace(links[0], serial=2), replace(links[1], serial=1))
        elif fault == "lost":
            sealed = (links[0], replace(links[1], returned=()))
        pipe.send(("SEAL", sealed))
        assert pipe.poll(180), "S06_RESTART_UNKNOWN"
        outcome = pipe.recv()
        restart.join(30)
        assert restart.exitcode == 0
    if fault is None:
        assert outcome == "FILLED" and q.counts(db) == (1, 1, 0)
    else:
        assert outcome == {"missing": "S06_MISSING_DELIVERY", "swapped": "S06_WRONG_TRANSACTION",
                           "serial": "S06_WRONG_SERIAL", "lost": "S06_WRONG_RETURN"}[fault]
        with connect(origin.schema) as reader, reader.transaction():
            _ready(reader, origin, ctx, root, h2, links[0].xid)
        q.emit("S06_STOP", reason=outcome, reserved_cents=10000, revision=2)


def test_s06_h2_restart_redeliver_outbox_twice(db, ctx, vectors, tmp_path):
    _exercise(db, ctx, vectors, tmp_path / "s06")


def test_s06_missing_delivery_blocks_claim(db, ctx, vectors, tmp_path):
    _exercise(db, ctx, vectors, tmp_path / "s06-missing", "missing")


def test_s06_swapped_transactions_block_claim(db, ctx, vectors, tmp_path):
    _exercise(db, ctx, vectors, tmp_path / "s06-swapped", "swapped")


def test_s06_swapped_serials_block_claim(db, ctx, vectors, tmp_path):
    _exercise(db, ctx, vectors, tmp_path / "s06-serial", "serial")


def test_s06_missing_duplicate_return_blocks_claim(db, ctx, vectors, tmp_path):
    _exercise(db, ctx, vectors, tmp_path / "s06-lost", "lost")
