"""S15/S16. One fresh QA-03 database, source directory and original I per node."""

import json
import sys
from contextlib import ExitStack
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from uuid import uuid4

import pytest

from backend.core.contracts import SCOPE, amount, decode, digest
from backend.data import outbox, quotes
from backend.oms import store
from backend.oms.qa03_terminal import FreezeUnavailable, confirm_expired
from backend.risk import dispatch, gate
from backend.risk.model import Keys, Verdict
from backend.simulator import evidence as sim
from backend.simulator.proof import project
from tests.acceptance.simulator import qa03_s05 as recovery
from tests.acceptance.simulator import qa03_s06 as workers
from tests.acceptance.simulator import qa03_s07_s08 as ack
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_s13_s14 import _anchor, _fixture
from tests.acceptance.simulator.qa03_s16_evidence import Evidence, PRECHECKS, STEPS
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.oms.conftest import connect
from tests.risk.conftest import ctx, vectors  # noqa: F401


def _start(db, ctx, vectors, root, case):
    fixture, scenario = _fixture(case)
    assert fixture["policy"]["quote_age_ms_limit"] == 5000
    raw, ctx = q.project(fixture, ctx, vectors)
    order = outbox.canonical_intent(decode(raw, "OrderIntent"))
    assert order["expires_at"] == ctx.mandate.expires_at == sim.timestamp(60000)
    assert (order["qty"], order["limit_price"], order["side"]) == ("10", "10.00", "BUY")
    assert ctx.portfolio.complete is True and not ctx.portfolio.outstanding
    assert (ctx.portfolio.cash_cents, ctx.portfolio.shares, ctx.portfolio.reserved_cents) == (100000, 0, 0)
    assert ctx.frozen is ctx.revoked is ctx.kill_switch is False
    database = recovery._database(db)
    origin = recovery.Origin(database[3], database, recovery._empty(db, root), raw,
                             Keys(*(str(uuid4()) for _ in range(4))))
    q.emit("INITIAL", case=case, database=database, control=origin.control, fixture=q.CHECKSUM,
           intent=digest(json.loads(raw)), keys=asdict(origin.keys), portfolio=asdict(ctx.portfolio))
    return fixture, scenario, origin, ctx


def _tick(ctx, now, at, name):
    stamp = datetime.fromisoformat(at)
    quote = replace(ctx.quote, snapshot_id=name, as_of=stamp, received_at=stamp, available_at=stamp)
    return replace(ctx, now=now, quote=quote, portfolio=replace(ctx.portfolio, as_of=now))


def _sample(db, ctx, stage):
    # Inspect the single raw intake sample before visible() excludes a future tick.
    # This read may reject. Only lookup() supplies an eligible dispatch quote.
    row, = db.execute("""
        SELECT xmin::text, instrument_id,snapshot_id,as_of,received_at,available_at,
               calendar_version,adjustment_version,license,delayed,bid_cents,ask_cents
        FROM data01.quote WHERE environment=%s AND account_id=%s
    """, SCOPE).fetchall()
    quote = quotes.Quote(*row[1:])
    assert quote == ctx.quote and quote is not ctx.quote
    q.emit(stage, clock=ctx.now, quote=asdict(quote), quote_xmin=row[0], backend=workers._session(db).pid)
    return row[0], quote


def _snapshot(tx, origin, window=None):
    db = tx.db
    assert recovery._database(db) == origin.database
    assert tx.state["frozen"] is False and not tx.pending
    if window is None:
        assert db.execute("""
            SELECT to_regclass('t4_control'), to_regclass('t4_inbox'), to_regclass('t4_receipt'),
                   to_regclass('t4_batch'), to_regclass('t4_ack_slot')
        """).fetchone() == (None,) * 5
    else:
        window.check_local(tx, origin)
    assert not set(tx.facts).intersection(("qa03_spend", "fill", "delivery"))
    audit = db.execute("SELECT xmin::text,* FROM oms_audit ORDER BY seq").fetchall()
    assert all(row[-1]["state"]["frozen"] is False for row in audit)
    owners = db.execute("SELECT kind,identity,xmin::text FROM oms_fact ORDER BY kind,identity").fetchall()
    data = [db.execute(f"SELECT xmin::text,to_jsonb(t) FROM data01.{table} t ORDER BY to_jsonb(t)").fetchall()
            for table in ("intake", "event_key", "delivery", "quote")]
    return q.wire((_anchor(db), tx.state, tx.facts, audit, owners, data))


def _result(tx, oracle, opening, counters=None):
    # Only the original T2 attempt can start this lab's sole source writer.
    if counters is None:
        assert not set(tx.facts).intersection(("attempt", "consumed_by", "mapping"))
        assert tx.state["deliveries"] == tx.state["watermark"] == 0
        counters = dict(C=0, S=0)
    observed = dict(calls=counters["C"], submissions=counters["S"],
                    ledger_business_events=len(tx.facts.get("qa03_spend", {})),
                    cash=amount(opening.cash_cents), position=str(opening.shares), reserved=amount(tx.state["reserved"]),
                    releases=len(tx.facts.get("release", {})))
    assert observed == oracle
    q.emit("ECONOMICS", observed=observed, control=_anchor(tx.db))


class _Denied(Exception):
    """Exit without recording T1 success on an audit-only rejection."""


def _entry(db, origin, ctx, reason, lease, first, initial, window=None):
    raw, keys = origin.raw, origin.keys
    with store.locked(db, "T1") as tx:
        assert tx.revision == 0 and tx.state == origin.control[3] and not tx.facts
        assert _anchor(db) == (origin.control[0], 0, origin.control[5])
        assert _snapshot(tx, origin, window) == initial
        owner, book = _sample(db, ctx, "SUBMIT_CHECK")
        assert owner == first[0] and book is not first[1] and book == first[1]
        current = replace(ctx, quote=book)
        intent, target = gate._validate(raw, current, "T1")
        assert current.mandate.valid_from <= current.now < intent["payload"]["expires_at"]
        assert gate._limits(current, intent["payload"], target, None)
        assert current.mandate.tick_cents == 1 and (book.bid_cents, book.ask_cents) == (999, 1000)
        assert quotes._session("SYNTH", book.as_of) == quotes._session("SYNTH", datetime.fromisoformat(ctx.now))
        plan = q.propose(db, raw, current, keys)
        assert plan.verdict == Verdict((reason,) if reason else ()) and plan.replay_id is None
        event = decode(plan.decision, "RiskDecision")
        risk = event["payload"]
        assert (event["event_id"], risk["decision_id"]) == (keys.event_id, keys.decision_id)
        assert risk["intent_id"] == intent["payload"]["intent_id"] and risk["intent_hash"] == intent["payload"]["intent_hash"]
        assert risk["evaluated_at"] == current.now and risk["expires_at"] == current.mandate.expires_at
        q.emit("T1_DECISION", session=asdict(current.session), intent=intent, decision=event)
        if reason:
            assert risk["allowed"] is False and risk["reason_codes"] == [reason]
            assert plan.binding_hash is plan.issuance is plan.reservation is None
            assert _snapshot(tx, origin) == initial
            raise _Denied(reason)
        assert quotes.lookup(db, SCOPE, "SYNTH", datetime.fromisoformat(ctx.now)) == book
        assert risk["allowed"] is True and plan.reservation.reserved_cents == 10000
        assert json.loads(plan.issuance)["authorization_id"] == keys.authorization_id
        assert outbox.record(db, SCOPE, intent, event, json.loads(plan.issuance), ctx.now) == (True, event)
        tx.add("originals", q.originals(ctx, raw, plan))
        tx.add("binding", plan.binding_hash)
        tx.add("reserve", asdict(plan.reservation))
        tx.state.update(status="PENDING", reserved=10000, lease=asdict(lease))
        t1 = workers._xid(db)
    return plan, t1


def _intake(db, root, origin, ctx, reason, oracle, lease, *, window=None, source=None):
    with db.transaction():
        quotes.store(db, SCOPE, ctx.quote)
    with connect(origin.schema) as reader, reader.transaction():
        initial = _snapshot(store.committed(reader), origin, window)
        first = _sample(reader, ctx, "H0_QUOTE")
        try:
            assert quotes.screen(first[1], datetime.fromisoformat(ctx.now)) == first[1]
        except ValueError as err:
            assert reason in ("QUOTE_STALE", "QUOTE_FUTURE") and err.args == (reason,)
        else:
            assert reason in (None, "AUTH_EXPIRED")
        preview = replace(ctx, quote=first[1], session=replace(ctx.session, operation="PREVIEW"))
        assert gate.preview(origin.raw, preview) == Verdict((reason,) if reason else ())
    try:
        plan, t1 = _entry(db, origin, ctx, reason, lease, first, initial, window)
    except _Denied as err:
        assert reason and err.args == (reason,)
        with connect(origin.schema) as reader, reader.transaction():
            tx = store.committed(reader)
            assert _snapshot(tx, origin) == initial
            assert not tx.facts and tx.revision == 0 and not outbox.pending(reader, SCOPE)
            recovery._no_dispatch(reader, root)
            _result(tx, oracle, ctx.portfolio)
        return None
    assert reason is None
    if window is not None:
        source.observe(origin, "T1_PENDING")
        batches = window.observe(origin, "T1_PENDING", revision=1)
        assert type(batches) is int and batches == 0
    ref = plan.reservation.intent_id
    assert list(map(str, outbox.pending(db, SCOPE))) == [ref]
    with store.locked(db, "RECEIVE") as tx:
        assert tx.revision == 1 and tx.state["lease"] == asdict(lease)
        assert recovery._status(db, t1) == "committed"
        assert _anchor(db)[:2] == (_owner(t1), 1)
        assert tx.state["frozen"] is False and tx.get("binding") == plan.binding_hash
        assert tx.get("originals") == q.originals(ctx, origin.raw, plan)
        assert q.wire(tx.get("reserve")) == q.wire(asdict(plan.reservation))
        result = q.receive_work(tx, origin.raw, ctx, origin.keys, plan)
        assert tuple(map(q.wire, result)) == (origin.raw, plan.decision, plan.issuance)
        received = workers._xid(db)
    return plan, t1, received


def _age(db, ctx, vectors, root, age, reason):
    fixture, case, origin, ctx = _start(db, ctx, vectors, root, "S15")
    assert case["actions"] == ["check_age_H0", "attempt_submit_with_freshness_check"]
    variants = {v["quote_age_seconds"]: v["oracle"] for v in case["variants"]}
    assert variants == {"4.999": "pending", "5.000": "unchanged", "5.001": "unchanged"}
    key = "unchanged" if age == -1 else variants[f"{age // 1000}.{age % 1000:03}"]
    oracle = fixture["oracles"][key]
    ctx = _tick(ctx, sim.timestamp(6000), sim.timestamp(6000 - age), "s15")
    assert datetime.fromisoformat(ctx.now) - ctx.quote.as_of == timedelta(milliseconds=age)
    pair = _intake(db, root, origin, ctx, reason, oracle, q.LEASE)
    if reason:
        assert pair is None
        return
    plan, _, _ = pair
    assert age == 4999
    with ExitStack() as stack:
        source, ticket = q.dispatch(db, origin.raw, ctx, plan, stack, root)
        cut = source.cut
        assert source.counters == dict(C=1, S=1, calls=("ACCEPTED",))
    # The original writer has exited. Read back by the T2 reference and original head.
    assert source.read((cut.checkpoint,)) == cut and cut.checkpoint.revision == 1
    cb, = cut.callbacks
    event = decode(cb.raw, "ExecutionReport")
    assert cb == cut.outcome.response and event["payload"]["status"] == "ACK" and event["occurred_at"] == ctx.now
    assert cut.outcome.ref == ticket.ref and cut.outcome.position == len(cut.records) == 7
    streams = project(cut.records, 10)
    assert streams["orders"] == [dict(ref=ticket.ref, order="O1", status="OPEN", status_at=None,
                                      cumulative=0, leaves=10)]
    assert streams["fills"] == [] and streams["balances"] == [["USD", "1000.00"]]
    assert streams["positions"] == [["SYNTH", 0]]
    with connect(origin.schema) as reader, reader.transaction():
        tx = store.committed(reader)
        _snapshot(tx, origin)
        q.verify_work(tx, ctx, origin.raw, plan)
        q.check_writes(reader)
        assert tx.revision == 4 and tx.state["status"] == "OPEN"
        assert tx.get("consumed_by") == tx.get("attempt")["attempt_id"] == ticket.attempt_id
        assert tx.get("mapping") == ack._mapping(cut.outcome)
        _result(tx, oracle, ctx.portfolio, source.counters)


def test_s15_age_4999_pending(db, ctx, vectors, tmp_path):
    _age(db, ctx, vectors, tmp_path / "gateway", 4999, None)


def test_s15_age_5000_stale(db, ctx, vectors, tmp_path):
    _age(db, ctx, vectors, tmp_path / "gateway", 5000, "QUOTE_STALE")


def test_s15_age_5001_stale(db, ctx, vectors, tmp_path):
    _age(db, ctx, vectors, tmp_path / "gateway", 5001, "QUOTE_STALE")


def test_s15_future_1ms(db, ctx, vectors, tmp_path):
    _age(db, ctx, vectors, tmp_path / "gateway", -1, "QUOTE_FUTURE")


def test_s16_expired_at_entry(db, ctx, vectors, tmp_path):
    fixture, case, origin, ctx = _start(db, ctx, vectors, tmp_path / "gateway", "S16")
    entry = case["variants"][0]
    assert case["actions"] == ["attempt_submit"] and entry["expires_at"] == "2026-01-05T14:29:59.999Z"
    ctx = replace(ctx, mandate=replace(ctx.mandate, expires_at=entry["expires_at"]))
    assert _intake(db, tmp_path / "gateway", origin, ctx, "AUTH_EXPIRED",
                   fixture["oracles"][entry["oracle"]], q.LEASE) is None


def _owner(xid):
    return str(int(xid) & 0xffffffff)


def _unused(root, directory):
    current = root.parent.stat()
    assert (current.st_dev, current.st_ino) == (directory.st_dev, directory.st_ino)
    assert not root.parent.is_symlink() and not list(root.parent.iterdir())


def _ready(tx, origin, ctx, pair, lease, root, directory, window=None):
    """The one v1 writer can only start after committed T2. Prove the entire prior prefix."""
    plan, t1, received = pair
    db = tx.db
    if window is None:
        _unused(root, directory)
        recovery._no_dispatch(db, root)
    snapshot = _snapshot(tx, origin, window)
    expected = dict(origin.control[3], status="READY", lease=asdict(lease), reserved=10000)
    assert tx.revision == 2 and q.wire(tx.state) == q.wire(expected)
    assert set(tx.facts) == {"originals", "binding", "reserve", "work"}
    assert all(list(items) == ["one"] for items in tx.facts.values())
    assert tx.get("reserve")["reservation_id"] == origin.keys.reservation_id
    q.verify_work(tx, ctx, origin.raw, plan)
    assert recovery._status(db, t1) == recovery._status(db, received) == "committed"
    a, b = _owner(t1), _owner(received)
    assert a != b and _anchor(db)[:2] == (b, 2)
    audit = db.execute("SELECT action,result,xmin::text,before_hash,snapshot FROM oms_audit ORDER BY seq").fetchall()
    assert [row[:3] for row in audit] == [("T1", "OK", a), ("RECEIVE", "OK", b)]
    assert audit[0][3] == origin.control[5]
    assert q.wire(audit[0][4]["state"]) == q.wire(dict(expected, status="PENDING"))
    assert q.wire(audit[1][4]["state"]) == q.wire(expected)
    assert audit[0][4]["additions"] == [["originals", "one"], ["binding", "one"], ["reserve", "one"]]
    assert audit[1][4]["additions"] == [["work", "one"]]
    assert db.execute("SELECT xmin::text FROM data01.intake").fetchall() == [(a,)]
    assert db.execute("SELECT xmin::text FROM data01.delivery").fetchall() == [(b,)]
    assert db.execute("SELECT xmin::text FROM data01.event_key").fetchall() == [(a,), (a,)]
    assert dict(ack._owners(db)) == dict(originals=a, reserve=a, binding=a, work=b)
    return snapshot


def _terminal(db, xid, expected):
    actual = recovery._status(db, xid)
    if actual not in ("committed", "aborted"):
        raise RuntimeError("BLOCKED:S16_TRANSACTION_OUTCOME", xid)
    assert actual == expected, (xid, actual, expected)


def _cleanup(db, origin, ctx, pair, lease, root, directory, before, observed, proof, window, source):
    plan, t1, received = pair
    try:
        with store.locked(db, "T2") as tx:
            db.execute("LOCK TABLE oms_fact,oms_audit,data01.intake,data01.delivery,"
                       "data01.event_key,data01.quote IN SHARE MODE")
            db.execute("LOCK TABLE t4_control,t4_inbox,t4_receipt,t4_ack_slot,t4_batch IN SHARE MODE")
            unit = (workers._session(db), workers._xid(db))
            unit[0].verify(origin.database, db.info.backend_pid)
            assert unit[1] not in (t1, received)
            assert _ready(tx, origin, ctx, pair, lease, root, directory, window) == before
            current_quote = quotes.lookup(db, SCOPE, "SYNTH", datetime.fromisoformat(observed.now))
            assert current_quote == observed.quote and current_quote.as_of == datetime.fromisoformat(observed.now)
            live = replace(observed, quote=current_quote, session=replace(
                ctx.session, operation="T2", principal=lease.holder, role="EXECUTOR"),
                portfolio=replace(observed.portfolio, outstanding=(plan.reservation,),
                                  reserved_cents=tx.state["reserved"]))
            assert live.now == live.portfolio.as_of == sim.timestamp(60001)
            assert live.mandate == ctx.mandate and live.revoked is False
            assert live.mandate.expires_at == json.loads(plan.issuance)["expires_at"] == sim.timestamp(60000)
            assert live.risk_version == ctx.risk_version and live.signal == ctx.signal and live.evidence == ctx.evidence
            fence = dispatch.Fence(SCOPE, "RISK", tx.get("binding"), tuple(tx.get("work")),
                                   dispatch.Lease(**tx.state["lease"]), True, True, True,
                                   tx.state["status"], None, None, None, True)
            assert _ready(store.committed(db), origin, ctx, pair, lease, root, directory, window) == before
            assert _snapshot(tx, origin, window) == before and (workers._session(db), workers._xid(db)) == unit
            # READY is the committed cut at refusal. Keep its tables locked
            # through T2 while Core observes revision 2 on a fresh connection.
            proof.ledger("denied", window, origin, 2, ctx.portfolio)
            source.observe(origin, "BEFORE_CONFIRM")
            assert (workers._session(db), workers._xid(db)) == unit

            # Inspect the original READY under the same lock after refusal,
            # before store.locked flushes any pending release or audit.
            def denied(verdict):
                expected = ("ACCOUNT_FROZEN", "AUTH_EXPIRED") if observed.frozen is None else ("AUTH_EXPIRED",)
                assert verdict == Verdict(expected)
                stored = store.committed(db)
                proof.oms("denied", stored)
                proof.source("denied", source, origin)
                if proof.gaps or proof.failures:
                    proof.require()
                assert _ready(stored, origin, ctx, pair, lease, root, directory, window) == before
                assert (workers._session(db), workers._xid(db)) == unit

            try:
                verdict = confirm_expired(tx, origin.raw, ctx, plan, live, fence, lease)
            except FreezeUnavailable as err:
                denied(err.args[0])
                assert _ready(tx, origin, ctx, pair, lease, root, directory, window) == before
                raise
            denied(verdict)
            assert live.frozen is tx.state["frozen"] is False and tx.result == "CLOSED"
            assert tx.state["status"] == "CLOSED" and tx.state["reserved"] == 0
            assert [(kind, key) for kind, key, _ in tx.pending] == [("release", "one")]
            assert tx.get("release") == dict(reservation_id=origin.keys.reservation_id,
                                             amount_minor=10000, reason="UNATTEMPTED", watermark=0)
            assert not set(tx.facts).intersection(("attempt", "attempt_hash", "consumed_by", "qa03_spend"))
            assert (workers._session(db), workers._xid(db)) == unit
    except FreezeUnavailable as err:
        assert live.frozen is None and tx.state["frozen"] is False and not tx.pending
        verdict, = err.args
        assert verdict == Verdict(("ACCOUNT_FROZEN", "AUTH_EXPIRED"))
        _terminal(db, unit[1], "aborted")
    q.emit("S16_T2", now=live.now, session=asdict(live.session), fence=asdict(fence),
           live_freeze=live.frozen, stored_freeze=tx.state["frozen"], verdict=asdict(verdict),
           transaction=unit[1], t1=t1, received=received)
    return unit[1]


def _after(origin, ctx, pair, lease, root, directory, before, xid, missing, proof, window, source, stage):
    with connect(origin.schema) as reader, reader.transaction():
        if recovery._database(reader) != origin.database:
            raise RuntimeError("BLOCKED:S16_DATABASE_IDENTITY")
        session = workers._session(reader)
        session.verify(origin.database, reader.info.backend_pid)
        tx = store.committed(reader)
        proof.oms(stage, tx)
        proof.readback(stage, source, window, origin, 2 if missing else 3, ctx.portfolio)
        if proof.gaps or proof.failures:
            proof.require()
        if missing:
            _terminal(reader, xid, "aborted")
            snapshot = _ready(tx, origin, ctx, pair, lease, root, directory, window)
            assert snapshot == before
        else:
            _terminal(reader, xid, "committed")
            snapshot = _snapshot(tx, origin, window)
            anchor, state, facts, audit, owners, data = json.loads(before)
            state.update(status="CLOSED", reserved=0, last_time=sim.timestamp(60001))
            facts["release"] = {"one": dict(reservation_id=origin.keys.reservation_id,
                                            amount_minor=10000, reason="UNATTEMPTED", watermark=0)}
            control, actual, rows, history, writes, current_data = json.loads(snapshot)
            assert control[:2] == [_owner(xid), 3] and _owner(xid) not in (anchor[0], _owner(pair[1]))
            assert q.wire((actual, rows, current_data)) == q.wire((state, facts, data))
            assert q.wire(history[:-1]) == q.wire(audit)
            assert history[-1][:5] == [_owner(xid), 3, "T2", "CLOSED", anchor[2]]
            assert q.wire(history[-1][6]["state"]) == q.wire(actual)
            assert history[-1][5] == control[2] and history[-1][6]["additions"] == [["release", "one"]]
            assert writes == sorted(owners + [["release", "one", _owner(xid)]])
            assert not outbox.pending(reader, SCOPE)
        q.emit(stage, anchor=_anchor(reader), observed_xid=xid, state=tx.state,
               release=tx.get("release"), reader=asdict(session))
        return snapshot, session


def _expiry(db, ctx, vectors, tmp_path, missing):
    from tests.core.qa03_unclaimed import BatchWindow

    root = tmp_path / "only-source" / "gateway"
    root.parent.mkdir()
    directory = root.parent.stat()
    fixture, case, origin, ctx = _start(db, ctx, vectors, root, "S16")
    evidence = "missing_freeze_state" if missing else "complete_unclaimed_ready"
    variant, = (v for v in case["variants"] if v.get("evidence") == evidence)
    assert case["actions"] == ["attempt_submit"]
    assert variant["oracle"] == ("held_ready" if missing else "expired_ready")
    assert variant["advance_clock_at"] == "H2" and variant["after"] == ["cleanup", "reread"]
    assert q.ms(variant["now"]) == 60001 and q.ms(q.LEASE.expires_at) == 30000
    # An original 90s synthetic lease on T1, never a renewal of the default 30s lease.
    lease = replace(q.LEASE, expires_at=sim.timestamp(90000))
    oracle = fixture["oracles"][variant["oracle"]]
    proof = Evidence(fixture["oracles"]["held_ready"], oracle, origin.keys.reservation_id)
    stage = "INITIAL"
    try:
        source = proof.open_source(db, origin, root, fixture)
        window = BatchWindow(db, origin)
        batches = window.observe(origin, "INITIAL", revision=0)
        assert type(batches) is int and batches == 0
        stage = "T1_PENDING"
        pair = _intake(db, root, origin, ctx, None, oracle, lease, window=window, source=source)
        stage = "H2"
        source.observe(origin, stage)
        now = variant["now"]
        observed = _tick(ctx, now, now, "s16-h2")
        if missing:
            observed = replace(observed, frozen=None)
        with db.transaction():
            quotes.store(db, SCOPE, observed.quote)
        with connect(origin.schema) as reader, reader.transaction():
            before = _ready(store.committed(reader), origin, ctx, pair, lease, root, directory, window)
            q.emit("H2_READY", anchor=_anchor(reader), clock=now, original_lease=asdict(lease),
                   t1=pair[1], received=pair[2], reservation=asdict(pair[0].reservation))
        stage = "denied"
        xid = _cleanup(db, origin, ctx, pair, lease, root, directory, before, observed, proof, window, source)
        proof.retain(stage, "verified", True)
        args = (origin, ctx, pair, lease, root, directory, before, xid, missing, proof, window, source)
        stage = "cleanup"
        closed, first = _after(*args, stage)
        proof.retain(stage, "verified", True)
        stage = "reread"
        reread, second = _after(*args, stage)
        assert first != second and reread == closed
        assert tuple(name for name, _ in source.history) == PRECHECKS + STEPS
        proof.retain(stage, "verified", True)
    except Exception as error:
        if error is not proof.source_error:
            if isinstance(error, AssertionError) or error.args == ("HISTORY_DAMAGED",):
                proof.failures.append(stage + ".invariant")
            proof.gaps.append(f"{stage}.{type(error).__name__}")
        result = proof.report()
        error.add_note(str(result))
        try:
            q.emit("S16_H2", **result)
        except Exception as output_error:
            error.add_note(f"S16_H2 output: {output_error!r}")
        if proof.failures:
            raise AssertionError("FAIL:S16_H2", result) from error
        raise RuntimeError("BLOCKED:S16_H2", result) from error
    q.emit("S16_H2", **proof.report())
    proof.require()


def test_s16_expired_ready_release_once(db, ctx, vectors, tmp_path):
    _expiry(db, ctx, vectors, tmp_path, False)


def test_s16_expired_ready_missing_freeze(db, ctx, vectors, tmp_path):
    _expiry(db, ctx, vectors, tmp_path, True)


@pytest.mark.parametrize("missing,stage,positive", [
    pytest.param(held, point, entered, id=f"{branch}-{point}-{fault}")
    for held, branch in ((False, "release"), (True, "held"))
    for point in PRECHECKS
    for entered, fault in ((True, "entered"), (False, "gap"))
])
def test_s16_source_output_loss(db, ctx, vectors, tmp_path, monkeypatch, missing, stage, positive):
    """Fault controls through _expiry. A seeded log frame is not a real submission."""
    from backend.simulator.source import _append_log, _transaction
    from tests.simulator import qa03_unclaimed as bridge

    read, emit = bridge.read_ready, q.emit
    error = OSError("S16_SOURCE_OUTPUT_LOST")
    reads, reports, forbidden = [], [], []
    index = PRECHECKS.index(stage)

    def observe(pin, *args, **kwargs):
        if len(reads) == index:
            entries = pin.root / "entries"
            if positive:
                # Exercise #87's actual registered reader, without a T2 or gateway.
                key = pin.key("C")
                with _transaction(entries, "rw") as conn:
                    _append_log(conn, key, 1, digest(key), b"ENTERED")
            else:
                head = entries / "checkpoint.db"
                head.rename(head.with_suffix(".held"))
        reads.append(pin)
        return read(pin, *args, **kwargs)

    def output(step, **fields):
        if step == "S16_SOURCE":
            reports.append(fields)
            if fields["stage"] == stage:
                raise error
        return emit(step, s16_output_control=(stage, "entered" if positive else "gap"), **fields)

    def trace(frame, event, value):
        if event == "call" and (frame.f_code is confirm_expired.__code__ or
                                (frame.f_code is store.Locked.add.__code__ and frame.f_locals["kind"] == "release")):
            forbidden.append(frame.f_code.co_name)

    monkeypatch.setattr(bridge, "read_ready", observe)
    monkeypatch.setattr(q, "emit", output)
    assert sys.getprofile() is None
    sys.setprofile(trace)
    try:
        with pytest.raises(AssertionError if positive else RuntimeError) as stopped:
            _expiry(db, ctx, vectors, tmp_path, missing)
        assert sys.getprofile() is trace
    finally:
        if sys.getprofile() is trace:
            sys.setprofile(None)

    assert stopped.value.__cause__ is error and not forbidden
    assert len(reads) == index + 1 and all(pin is reads[0] for pin in reads)
    assert tuple(row["stage"] for row in reports) == PRECHECKS[:index + 1]
    assert reports[-1]["intact"] is True and reports[-1]["run"] == reads[0].run
    code, result = stopped.value.args
    verdict = "FAIL" if positive else "BLOCKED"
    assert code == verdict + ":S16_H2" and result["business"] == verdict
    assert result["violations"] == ([stage + ".C"] if positive else [])
    assert {stage + ".source_output", stage + ".source.OSError"} <= set(result["missing"])
    sample = result["interrupted_source"][stage]
    assert sample == {key: value for key, value in reports[-1].items() if key not in ("intact", "stage")}
    assert sample["submissions"] == 0 and sample["writer"] is False
    if positive:
        assert sample["calls"] == sample["entries"]["revision"] == 1
    else:
        assert sample["calls"] is sample["entries"] is None and stage + ".C" in result["missing"]

    # Check only the committed OMS prefix. Never repeat the failed observation.
    with db.transaction():
        tx = store.committed(db)
        assert (tx.revision, tx.state["status"], tx.state["reserved"]) == (
            (0, "EMPTY", 0), (1, "PENDING", 10000), (2, "READY", 10000), (2, "READY", 10000))[index]
        assert not {"release", "attempt", "consumed_by", "qa03_spend"}.intersection(tx.facts)


def _grade_example(*, released=False, omit=(), changes=None):
    """Pure decision table. These values never enter the two database nodes."""
    fixture, _ = _fixture("S16")
    held = fixture["oracles"]["held_ready"]
    final = fixture["oracles"]["expired_ready"] if released else held
    proof = Evidence(held, final, "example-reserve")
    for step in STEPS:
        closed = released and step != "denied"
        row = dict(C=0, S=0, L=0, cash_cents=100000, shares=0, reserved=0 if closed else 10000,
                   releases=int(closed), status="CLOSED" if closed else "READY",
                   reservation_id="example-reserve", spent=0, consumed=False, verified=True)
        for key, value in row.items():
            name = f"{step}.{key}"
            if name not in omit:
                proof.retain(step, key, (changes or {}).get(name, value))
    return proof


def test_s16_h2_complete_business_evidence():
    proof = _grade_example()
    proof.require()
    result = proof.report()
    assert result["business"] == "PASS" and not result["missing"]
    assert result["optional"] == {"cleanup.transaction": "UNKNOWN", "physical_no_write": "UNKNOWN"}
    assert not any(delta for row in result["deltas"].values() for delta in row.values())
    released = _grade_example(released=True)
    released.require()
    changes = released.report()["deltas"]
    assert (changes["cleanup"]["reserved"], changes["cleanup"]["releases"]) == (-10000, 1)
    assert not any(changes["reread"].values())


@pytest.mark.parametrize("absent", ["denied.C", "cleanup.S", "reread.L", "cleanup.reservation_id",
                                    "reread.cash_cents", "denied.shares", "reread.verified"])
def test_s16_h2_missing_required(absent):
    proof = _grade_example(omit=(absent,))
    with pytest.raises(RuntimeError) as error:
        proof.require()
    code, result = error.value.args
    assert code == "BLOCKED:S16_H2" and result["missing"] == [absent] and not result["violations"]


@pytest.mark.parametrize("bad", ["denied.C", "cleanup.S", "reread.L", "cleanup.reserved",
                                 "cleanup.releases", "denied.consumed"])
def test_s16_h2_fail_survives_gap(bad):
    changed = True if bad == "denied.consumed" else 1
    proof = _grade_example(changes={bad: changed, "reread.C": False}, omit=("reread.verified",))
    with pytest.raises(AssertionError) as error:
        proof.require()
    code, result = error.value.args
    assert code == "FAIL:S16_H2" and result["violations"] == [bad]
    assert result["missing"] == ["reread.C", "reread.verified"]
