"""S07/S08. The original venue survives the OMS writer. No second submit."""

import json
import os
import signal
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest

from backend.core.contracts import Acceptance, SCOPE, SOURCE, decode, digest
from backend.core.ledger import HistoryError, Ledger
from backend.data import outbox
from backend.oms import store
from backend.risk.model import Keys, Plan
from backend.simulator import evidence as sim
from backend.simulator.gateway import Gateway
from backend.simulator.proof import QUERY, packet
from tests.acceptance.simulator import qa03_s05 as recovery
from tests.acceptance.simulator import qa03_s06 as workers
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.oms.conftest import connect
from tests.risk.conftest import ctx, vectors  # noqa: F401


@dataclass(frozen=True)
class Call:
    backend: int
    xid: str
    plan: Plan
    config: sim.Config
    source: sim.Origin
    root: Path
    facts: bytes
    owners: tuple

    @property
    def ref(self):
        return self.source.attempt.ref

    def read(self, prior=None):
        from backend.simulator.source import read_committed

        return read_committed(self.root, self.config, self.source, q.SESSIONS.get, "oms", self.ref,
                              retained=() if prior is None else (prior,))


def _owners(db):
    return tuple(db.execute("SELECT kind,xmin::text FROM oms_fact WHERE kind <> 'mapping' ORDER BY kind"))


def _mapping(accepted):
    ack = accepted.response
    return dict(ref=accepted.ref, order=accepted.order_id, position=accepted.position,
                ack=ack.raw.decode(), callback=ack.callback_id)


def _verify(tx, origin, ctx, call, revision, *, mapped=None):
    assert recovery._database(tx.db) == origin.database
    assert recovery._status(tx.db, call.xid) == "aborted"
    assert tx.revision == revision
    q.verify_work(tx, ctx, origin.raw, call.plan, frozen=revision >= 4)
    ticket = call.source.attempt
    assert tx.get("consumed_by") == tx.get("attempt")["attempt_id"] == ticket.attempt_id
    assert digest(tx.get("attempt")) == tx.get("attempt_hash")
    assert q.wire({k: v for k, v in tx.facts.items() if k != "mapping"}) == call.facts
    assert _owners(tx.db) == call.owners
    audit = tx.db.execute("SELECT action,result,xmin::text FROM oms_audit ORDER BY seq").fetchall()
    assert [row[:2] for row in audit] == [
        ("T1", "OK"), ("RECEIVE", "OK"), ("T2", "OK"), ("RECOVER", "UNKNOWN"), ("T3", "ACCEPTED")
    ][:revision]
    assert len({row[2] for row in audit}) == revision
    t1, received, claimed = (row[2] for row in audit[:3])
    assert dict(call.owners) == dict(originals=t1, binding=t1, reserve=t1, work=received,
                                     attempt=claimed, attempt_hash=claimed, consumed_by=claimed)
    assert tx.db.execute("SELECT xmin::text FROM data01.intake").fetchall() == [(t1,)]
    assert tx.db.execute("SELECT xmin::text FROM data01.delivery").fetchall() == [(received,)]
    assert tx.db.execute("SELECT xmin::text FROM oms_control").fetchall() == [(audit[-1][2],)]
    state = dict(origin.control[3], lease=asdict(q.LEASE), reserved=10000, status="ATTEMPTED")
    if revision == 4:
        state.update(status="UNKNOWN", frozen=True, since=tx.get("attempt")["claimed_at"])
    if mapped is None:
        assert revision < 5 and "mapping" not in tx.facts
    else:
        cut, xid = mapped
        assert revision == 5 and recovery._status(tx.db, xid) == "committed"
        assert tx.facts["mapping"] == {"one": _mapping(cut.outcome)}
        assert audit[-1][2] == str(int(xid) & 0xffffffff)
        assert tx.db.execute("SELECT xmin::text FROM oms_fact WHERE kind='mapping'").fetchall() == [
            (audit[-1][2],)]
        state.update(status="OPEN", frozen=True, watermark=len(cut.records))
    assert q.wire(tx.state) == q.wire(state)


def _submit(pipe, origin, ctx, root, case):
    with pipe, connect(origin.schema) as db:
        assert recovery._database(db) == origin.database and recovery._empty(db, root) == origin.control
        plan = q.issue(db, origin.raw, ctx, origin.keys)
        attempt = q.claim(db, origin.raw, ctx, plan)
        try:
            with store.locked(db, "CALL") as tx:
                config, source, local, review = q.submission(tx, ctx, origin.raw, plan, attempt)
                session = workers._session(db)
                call = Call(session.pid, workers._xid(db), plan, config, source, root,
                            q.wire(tx.facts), _owners(db))
                q.check(tx, "H3", ctx, origin.raw, plan, attempt)
                pipe.send((call, session, local, review))
                response = q.receive(pipe)
                if case == "S07":
                    assert type(response) is TimeoutError and response.args == ("ACK_LOST",)
                    raise response
                assert response.state == "ACCEPTED" and response.ref == call.ref
                assert decode(response.response.raw, "ExecutionReport")["payload"]["status"] == "ACK"
                assert tx.get("mapping") is None and not tx.pending
                pipe.send(("H4", response.response))
                pipe.recv()
                raise AssertionError("H4_WRITER_SURVIVED")
        except TimeoutError as error:
            assert case == "S07" and error.args == ("ACK_LOST",)
        _recover(db, pipe, origin, ctx, call, case)


def _restart(pipe, origin, ctx, call):
    with pipe, connect(origin.schema) as db:
        assert workers._session(db).pid != call.backend
        _recover(db, pipe, origin, ctx, call, "S08")


def _replay(db, origin, ctx, call):
    with db.transaction():
        tx = store.committed(db)
        _verify(tx, origin, ctx, call, 4)
        portfolio = replace(ctx.portfolio, reserved_cents=tx.state["reserved"],
                            outstanding=(replace(call.plan.reservation, state=tx.state["status"]),))
        current = replace(ctx, portfolio=portfolio, frozen=tx.state["frozen"], connected=False)
        replay = q.propose(db, origin.raw, current, origin.keys)
        assert replay.verdict.reasons == ("REPLAY",) and replay.replay_id == call.ref
        assert replay.decision is replay.issuance is replay.reservation is None
        assert outbox.replay(db, SCOPE, json.loads(origin.raw)) == json.loads(call.plan.decision)
        _verify(store.committed(db), origin, ctx, call, 4)
        q.emit("S07_REPLAY", ref=call.ref, reserved=tx.state["reserved"], status=tx.state["status"])


def _h7(call, case, first, snapshot, checkpoint, prior):
    """Check the actual transport copy against an independent committed projection."""
    cut = call.read(prior)
    assert cut.checkpoint == checkpoint and cut.outcome == first.outcome
    assert cut.records[:7] == first.records and cut.callbacks[:1] == first.callbacks
    assert cut.records[-1]["content"] == dict(revision=4, binding=asdict(call.source.attempt), query=QUERY)
    expected = packet(cut.records, 10)
    assert snapshot.records == expected.records and snapshot.watermark == len(cut.records)
    if q.wire(asdict(snapshot)) != q.wire(asdict(expected)):
        if case == "S07":
            assert expected.pages[2]["stream"] == "fills"
            damaged = replace(expected, pages=expected.pages[:2] + expected.pages[3:])
            assert q.wire(asdict(snapshot)) == q.wire(asdict(damaged))
            return "MISSING_PAGE", cut
        damaged = replace(expected, manifest=dict(expected.manifest, prefix="wrong"))
        assert q.wire(asdict(snapshot)) == q.wire(asdict(damaged))
        return "WRONG_DIGEST", cut
    assert [row["kind"] for row in cut.records[7:]] == (
        ["MATCH", "STATUS", "BARRIER", "BARRIER"] if case == "S07" else ["BARRIER", "BARRIER"])
    streams = {page["stream"]: page["rows"] for page in snapshot.pages}
    assert len(streams) == len(snapshot.pages) == 7
    outcome, = streams["outcomes"]
    assert outcome["binding"] == asdict(call.source.attempt) and outcome["state"] == "ACCEPTED"
    order, = streams["orders"]
    assert (order["ref"], order["order"]) == (call.ref, first.outcome.order_id)
    assert streams["corrections"] == [] and streams["unsettled"] == [["USD", "0.00"]]
    if case == "S07":
        assert streams == q.filled_streams(cut)
        assert streams["positions"] == [["SYNTH", 10]] and streams["balances"] == [["USD", "900.00"]]
        match, = streams["fills"]
        p = match["economics"]
        assert p["execution_id"] == "qa-e1" and p["intent_id"] == p["client_order_ref"] == call.ref
        assert (p["qty_delta"], p["price"], p["fee"], p["side"], p["instrument_id"]) == (
            "10", "10.00", "0.00", "BUY", "SYNTH")
    else:
        assert order["status"] == "OPEN" and not streams["fills"] and cut.callbacks == first.callbacks
        assert streams["positions"] == [["SYNTH", 0]] and streams["balances"] == [["USD", "1000.00"]]
    return "COMPLETE", cut


def _recover(db, pipe, origin, ctx, call, case):
    assert recovery._status(db, call.xid) == "aborted"
    pipe.send(("BEFORE_RECOVER", os.getpid(), workers._session(db)))
    checkpoint = q.receive(pipe)
    if checkpoint is None:
        pipe.send(("MISSING_CHECKPOINT", None))
        return
    try:
        first = _freeze(db, origin, ctx, call, checkpoint)
    except sqlite3.OperationalError as error:
        # Only report once the outer PostgreSQL transaction has unwound.
        store._idle(db)
        pipe.send(error)
        return
    if case == "S07":
        _replay(db, origin, ctx, call)
    pipe.send((os.getpid(), workers._session(db)))
    _map(db, pipe, origin, ctx, call, case, first)


def _freeze(db, origin, ctx, call, checkpoint):
    with store.locked(db, "RECOVER") as tx:
        _verify(tx, origin, ctx, call, 3)
        first = call.read(checkpoint)
        assert first.checkpoint == checkpoint and checkpoint.revision == 1 and len(first.records) == 7
        assert first.outcome.state == "ACCEPTED" and first.outcome.ref == call.ref
        assert first.callbacks == (first.outcome.response,)
        assert decode(first.callbacks[0].raw, "ExecutionReport")["payload"]["status"] == "ACK"
        tx.state.update(status="UNKNOWN", frozen=True, since=tx.get("attempt")["claimed_at"])
        tx.outcome("UNKNOWN")
    return first


def _map(db, pipe, origin, ctx, call, case, first):
    bad, tip = q.receive(pipe)
    with db.transaction():
        _verify(store.committed(db), origin, ctx, call, 4)
        reason, rejected = _h7(call, case, first, bad, tip, first.checkpoint)
        assert reason in ("MISSING_PAGE", "WRONG_DIGEST")
    pipe.send(reason)
    next_read = q.receive(pipe)
    if next_read is None:
        return
    good, current = next_read
    with store.locked(db, "T3") as tx:
        _verify(tx, origin, ctx, call, 4)
        verdict, cut = _h7(call, case, first, good, current, rejected.checkpoint)
        assert verdict == "COMPLETE" and good.watermark == bad.watermark + 1
        assert current.revision == tip.revision + 1
        assert cut.records[:-1] == rejected.records and cut.callbacks == rejected.callbacks
        xid = workers._xid(db)
        tx.add("mapping", _mapping(cut.outcome))
        tx.state.update(status="OPEN", since=None, watermark=good.watermark)
        tx.outcome("ACCEPTED")
        assert call.read(current) == cut
    pipe.send(xid)


def _match(gateway, ref, e1):
    return gateway.match("venue", ref, e1["execution_id"], int(e1["quantity_delta"]), e1["price"])


def _check_venue(gateway, call, case, cut):
    result = "ACK_LOST" if case == "S07" else "ACCEPTED"
    assert gateway.counters("oms") == dict(C=1, S=1, calls=(result,))
    assert call.read(cut.checkpoint) == cut


def _queries(db, pipe, process, origin, ctx, call, gateway, local, review, first, case, e1, stop):
    _waiting(pipe, process, origin, call, case)
    return _after_wait(db, pipe, process, origin, ctx, call, gateway, local, review, first, case, e1, stop)


def _after_wait(db, pipe, process, origin, ctx, call, gateway, local, review, first, case, e1, stop):
    pipe.send(first.checkpoint)
    response = q.receive(pipe)
    if isinstance(response, sqlite3.OperationalError):
        raise response
    pid, session = response
    assert pid == process.pid
    session.verify(origin.database, session.pid)
    assert (session.pid == call.backend) is (case == "S07")
    with db.transaction():
        held = store.committed(db)
        _verify(held, origin, ctx, call, 4)
    _check_venue(gateway, call, case, first)
    if case == "S07":
        with pytest.raises(ConnectionError, match="^DISCONNECTED$"):
            gateway.lookup("oms", call.ref)
        fill = _match(gateway, call.ref, e1)
        gateway.refresh("venue", local, replace(review, frozen=held.state["frozen"],
                                                unknown_since=q.ms(held.state["since"])))
        assert gateway.fence_reason("oms") == "FENCED"
        gateway.verify_callback("oms", call.ref, fill)
    assert gateway.lookup("oms", call.ref) == first.outcome
    bad = gateway.query("oms", call.ref, 4, omit_page=2 if case == "S07" else None)
    if case == "S08":
        # Change only the transmitted manifest. Preserve all committed records.
        bad = replace(bad, manifest=dict(bad.manifest, prefix="wrong"))
    assert gateway.complete("oms", call.ref, bad, 4) is False
    rejected = call.read(first.checkpoint)
    if case == "S07":
        assert rejected.callbacks[1] == fill
    pipe.send((bad, rejected.checkpoint))
    reason = q.receive(pipe)
    assert reason == ("MISSING_PAGE" if case == "S07" else "WRONG_DIGEST")
    with db.transaction():
        _verify(store.committed(db), origin, ctx, call, 4)
    _check_venue(gateway, call, case, rejected)
    q.emit(case + "_HOLD", reason=reason, revision=4, reserved_cents=10000,
           checkpoint=asdict(rejected.checkpoint))
    if stop:
        pipe.send(None)
        cut = rejected
        mapped = None
    else:
        good = gateway.query("oms", call.ref, 4)
        assert gateway.complete("oms", call.ref, good, 4) is True
        assert gateway.reread("oms", call.ref, good.watermark) == good
        cut = call.read(rejected.checkpoint)
        assert cut.records == tuple(good.records)
        pipe.send((good, cut.checkpoint))
        mapped = (cut, q.receive(pipe))
    process.join(30)
    assert process.exitcode == 0
    _check_venue(gateway, call, case, cut)
    return mapped


@contextmanager
def _before_recover(db, origin, ctx, root, case):
    with workers._worker(_submit, origin, ctx, root, case) as (pipe, writer):
        call, session, local, review = q.receive(pipe)
        assert recovery._locked_session(db, origin, call.backend, call.xid) == session
        ticket = call.source.attempt
        gateway = Gateway(call.config, call.source, local, review, q.SESSIONS.get,
                          fault="LOSE_ACK" if case == "S07" else None, source_dir=root)
        gateway.preflight(ticket.owner, ticket)
        assert gateway.lookup("oms", call.ref) is None
        assert gateway.counters("oms") == dict(C=0, S=0, calls=())
        try:
            response = gateway.submit(ticket.owner, ticket)
        except TimeoutError as error:
            assert case == "S07" and error.args == ("ACK_LOST",)
            response = error
        first = call.read()
        assert first.checkpoint.revision == 1 and first.outcome.position == 7
        assert first.outcome.ref == call.ref and first.outcome.state == "ACCEPTED"
        assert decode(first.outcome.response.raw, "ExecutionReport")["payload"]["status"] == "ACK"
        _check_venue(gateway, call, case, first)
        pipe.send(response)
        if case == "S07":
            assert type(response) is TimeoutError
            yield pipe, writer, call, gateway, local, review, first
        else:
            assert response == first.outcome and q.receive(pipe) == ("H4", response.response)
            assert recovery._locked_session(db, origin, call.backend, call.xid) == session
            assert db.execute("SELECT revision FROM oms_control").fetchall() == [(3,)]
            assert not db.execute("SELECT 1 FROM oms_fact WHERE kind='mapping'").fetchall()
            q.emit("H4", pid=writer.pid, session=asdict(session), xid=call.xid, ack=asdict(response.response))
            writer.kill()
            writer.join(30)
            assert writer.exitcode == -signal.SIGKILL
            recovery._await_exit(origin, call, session, stage="H4")
            with db.transaction():
                _verify(store.committed(db), origin, ctx, call, 3)
            with workers._worker(_restart, origin, ctx, call) as (other, restart):
                assert restart.pid != writer.pid
                yield other, restart, call, gateway, local, review, first


def _waiting(pipe, process, origin, call, case):
    stage, pid, session = q.receive(pipe)
    assert stage == "BEFORE_RECOVER" and pid == process.pid
    session.verify(origin.database, session.pid)
    assert (session.pid == call.backend) is (case == "S07")
    return session


def _handoff(db, origin, ctx, root, case, e1, stop):
    with _before_recover(db, origin, ctx, root, case) as (pipe, process, call, gateway, local, review, first):
        mapped = _queries(db, pipe, process, origin, ctx, call, gateway, local, review, first, case, e1, stop)
    return call, gateway, mapped


def _instance(call, tx, gateway, cut, fill, case):
    """Separate Ledger regression. Never run as a fallback from a failed T4."""
    t = call.source.attempt
    risk = json.loads(call.plan.decision)["payload"]
    accepted = Acceptance(SCOPE, SOURCE, t.attempt_id, tx.get("consumed_by"), t.epoch,
                          tx.get("mapping")["ref"], risk["intent_hash"], t.grant.decision_hash,
                          *tx.get("work")[2:], risk["reserved_amount"])
    book = Ledger(intent=call.source.intent, decision=call.plan.decision, accepted=accepted,
                  cash={"USD": "1000.00"}, live_enabled=False, allow_options=False)
    assert q.economics(book.account()) == (1000, 0, 100, 0)
    assert book.consume(fill.raw, source=SOURCE, callback_id=fill.callback_id) == "BOOKED"
    after = book.account()
    assert q.economics(after) == (900, 10, 0, 1) and after["status"] == "FILLED"
    booked, = book.audit()
    assert booked["callback_id"] == fill.callback_id and booked["execution_id"] == "qa-e1"
    assert booked["attempt_id"] == t.attempt_id and booked["reservation_id"] == t.reservation_id
    assert booked["batch"] == dict(execution_id="qa-e1", shares=10, securities_debit="100.00",
                                   cash_credit="100.00")
    if case == "S07":
        late, = gateway.replay("oms", call.ref, (2,))
        gateway.verify_callback("oms", call.ref, late)
        assert late == fill == cut.callbacks[1]
        assert book.consume(late.raw, source=SOURCE, callback_id=late.callback_id) == "DUPLICATE"
        original, duplicate = book.audit()
        assert original == booked and duplicate["batch"] is None and duplicate["result"] == "DUPLICATE"
        assert duplicate["transaction_id"] != booked["transaction_id"]
        assert duplicate["before"] == duplicate["after"] and book.account() == after
    q.emit(case + "_INSTANCE_ONLY", account=after, receipts=book.audit(), durable="BLOCKED")


def _exercise(db, ctx, vectors, root, case, target):
    data = q.INPUT.read_bytes()
    assert sha256(data).hexdigest() == q.CHECKSUM
    qa = json.loads(data)
    scenario, = (s for s in qa["scenarios"] if s["id"] == case)
    assert scenario["actions"] == {
        "S07": ["accept_H3_drop_ack_disconnect", "replay_I", "H7_missing_page",
                "H7_original_filled_E1", "late_E1"],
        "S08": ["crash_H4", "restart", "H7_wrong_digest", "H7_original_open", "E1"],
    }[case]
    e1 = qa["executions"]["E1"]
    assert scenario["input"] == e1["order_alias"] == "I" and scenario["oracle"] == "filled_once"
    assert qa["initial_state"]["cash"] == "1000.00" and qa["initial_state"]["positions"] == {"SYNTH": "0"}
    assert not ctx.portfolio.outstanding
    assert (ctx.portfolio.cash_cents, ctx.portfolio.shares, ctx.portfolio.reserved_cents) == (100000, 0, 0)
    raw, ctx = q.project(qa, ctx, vectors)
    database = recovery._database(db)
    origin = recovery.Origin(database[3], database, recovery._empty(db, root), raw,
                             Keys(*(str(uuid4()) for _ in range(4))))
    q.emit(case, scenario=scenario, fixture=q.CHECKSUM, target=target, database=database)
    call, gateway, mapped = _handoff(db, origin, ctx, root, case, e1, target == "stop")
    with connect(origin.schema) as reader:
        with reader.transaction():
            tx = store.committed(reader)
            if target == "stop":
                assert mapped is None
                _verify(tx, origin, ctx, call, 4)
                return
            _verify(tx, origin, ctx, call, 5, mapped=mapped)
            anchor, = reader.execute("SELECT revision,fingerprint FROM oms_control").fetchall()
        good, xid = mapped
        _check_venue(gateway, call, case, good)
        q.emit(case + "_MAPPED", mapping=tx.get("mapping"), xid=xid, anchor=anchor, reserved_cents=10000)
        if case == "S07":
            fill, = gateway.replay("oms", call.ref, (2,))
        else:
            fill = _match(gateway, call.ref, e1)
        event = gateway.verify_callback("oms", call.ref, fill)
        p = event["payload"]
        assert (p["execution_id"], p["qty_delta"], p["price"], p["fee"]) == (
            e1["execution_id"], e1["quantity_delta"], e1["price"], e1["fee"])
        cut = call.read(good.checkpoint)
        assert cut.outcome == good.outcome and cut.callbacks[1] == fill
        assert cut.checkpoint.revision == good.checkpoint.revision + int(case == "S08")
        q.filled_streams(cut)
        if target == "instance":
            _instance(call, tx, gateway, cut, fill, case)
        else:
            from backend.core.t4 import T4
            assert target == "boundary"
            report = replace(ctx.session, principal="sim1", role="LOCAL_SIM", operation="REPORT")
            t4 = T4(call.source, call.plan.binding_hash, report, root, call.config, q.SESSIONS.get,
                    cut.checkpoint, qa["initial_state"]["cash"], e1["execution_id"], anchor)
            with pytest.raises(HistoryError) as caught:
                t4.initialize(reader)
            assert caught.value.args == ("T4_ORIGINAL_TRANSACTION",)
            q.emit(case + "_T4_BLOCKED", reason=str(caught.value), durable="NOT_BOOKED")
        _check_venue(gateway, call, case, cut)
        with reader.transaction():
            _verify(store.committed(reader), origin, ctx, call, 5, mapped=mapped)
            assert reader.execute("""
                SELECT to_regclass('t4_control'), to_regclass('t4_inbox'),
                       to_regclass('t4_receipt'), to_regclass('t4_batch')
            """).fetchone() == (None,) * 4


def test_s07_h3_ack_lost_replay_i_h7_late_e1_instance(db, ctx, vectors, tmp_path):
    _exercise(db, ctx, vectors, tmp_path / "s07", "S07", "instance")


def test_s08_h4_restart_h7_open_e1_instance(db, ctx, vectors, tmp_path):
    _exercise(db, ctx, vectors, tmp_path / "s08", "S08", "instance")


def test_s07_missing_page_holds(db, ctx, vectors, tmp_path):
    _exercise(db, ctx, vectors, tmp_path / "s07", "S07", "stop")


def test_s08_wrong_digest_holds(db, ctx, vectors, tmp_path):
    _exercise(db, ctx, vectors, tmp_path / "s08", "S08", "stop")


def test_s07_t4_boundary(db, ctx, vectors, tmp_path):
    _exercise(db, ctx, vectors, tmp_path / "s07", "S07", "boundary")


def test_s08_t4_boundary(db, ctx, vectors, tmp_path):
    _exercise(db, ctx, vectors, tmp_path / "s08", "S08", "boundary")
