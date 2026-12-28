"""S22. One attempt on the original I in a fresh SIMULATOR/A lab per node."""

import sys
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import timedelta

import pytest

from backend.core.contracts import SCOPE, amount, decode, digest
from backend.data import outbox
from backend.oms import store
from backend.risk import dispatch, gate
from backend.risk.model import Verdict
from backend.simulator import evidence as sim
from tests.acceptance.simulator import qa03_s05 as recovery
from tests.acceptance.simulator import qa03_s06 as workers
from tests.acceptance.simulator import qa03_s15 as prior
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.oms.conftest import connect
from tests.risk.conftest import ctx, vectors  # noqa: F401


H0 = {
    "delayed_quote": "QUOTE_DELAYED",
    "future_quote": "QUOTE_FUTURE",
    "stale_positions": "POSITIONS_STALE",
    "missing_entitlement": "ENTITLEMENT_MISSING",
}


def _start(db, ctx, vectors, root, fault):
    root.parent.mkdir()
    fixture, case, origin, ctx = prior._start(db, ctx, vectors, root, "S22")
    assert case["actions"] == ["attempt_submit"]
    assert [v["fault"] for v in case["variants"]] == [*H0, "unknown_broker_health"]
    variant, = (v for v in case["variants"] if v["fault"] == fault)
    checked = gate._validate(origin.raw, ctx, "T1")
    assert type(checked) is tuple and gate._risk(ctx, *checked) == Verdict(())
    assert ctx.quote.as_of == ctx.quote.received_at == ctx.quote.available_at == sim.START
    assert ctx.connected is ctx.healthy is ctx.reconciled is ctx.entitled is True
    q.emit("S22_INPUT", variant=variant)
    return variant, fixture["oracles"][variant["oracle"]], origin, ctx


@contextmanager
def _observe(*, h0, case="S22"):
    """Retain actual risk returns and local entries, never infer durable counts."""
    from backend.core.t4 import T4
    from backend.simulator.source import _Writer

    downstream = {f.__code__: f.__qualname__ for f in (
        q.Gateway.submit, _Writer._insert, q.Ledger.consume, T4.initialize, T4.receive, T4.settle)}
    if h0:
        downstream.update({f.__code__: f.__qualname__ for f in (outbox.record, outbox.receive, store.Locked.add)})
    decisions = {gate.plan_t1.__code__, q.commit_intent.__code__, q.issue.__code__,
                 dispatch.recheck.__code__}
    calls, returns = dict.fromkeys(downstream.values(), 0), []

    def observe(frame, event, value):
        code = frame.f_code
        if event == "call" and code in downstream:
            calls[downstream[code]] += 1
        if event == "return" and code in decisions:
            returns.append((code.co_name, value))

    assert sys.getprofile() is None
    sys.setprofile(observe)
    try:
        yield returns
        q.emit(f"{case}_THREAD_ENTRIES", counts=calls)
        assert sys.getprofile() is observe and not any(calls.values()), calls
    finally:
        if sys.getprofile() is observe:
            sys.setprofile(None)


def _economics(tx, oracle, portfolio, **evidence):
    expected = oracle.copy()
    counts = [expected.pop(key) for key in ("calls", "submissions", "ledger_business_events")]
    assert counts == [0, 0, 0]
    assert not set(tx.facts).intersection(("qa03_spend", "attempt", "attempt_hash", "consumed_by", "mapping"))
    observed = dict(cash=amount(portfolio.cash_cents), position=str(portfolio.shares),
                    reserved=amount(tx.state["reserved"]), releases=len(tx.facts.get("release", {})))
    assert observed == expected
    q.emit("S22_READBACK", opening_and_oms=observed, expected_csl=counts, independent_csl="UNKNOWN",
           o5=["UNKNOWN", "UNKNOWN"], oms_spend_keys=len(tx.facts.get("qa03_spend", {})), **evidence)


def _changed(ctx, fault):
    if fault == "delayed_quote":
        return replace(ctx, quote=replace(ctx.quote, delayed=True))
    if fault == "future_quote":
        at = sim.START + timedelta(milliseconds=1)
        return replace(ctx, quote=replace(ctx.quote, as_of=at, received_at=at, available_at=at))
    if fault == "stale_positions":
        return replace(ctx, portfolio=replace(ctx.portfolio, as_of="2026-01-05T14:29:55.000Z"))
    assert fault == "missing_entitlement" and ctx.quote.license == "SYNTHETIC_ONLY"
    return replace(ctx, entitled=False)


@pytest.mark.parametrize("fault", list(H0))
def test_s22_h0(db, ctx, vectors, tmp_path, fault):
    root = tmp_path / "only-source" / "gateway"
    variant, oracle, origin, ctx = _start(db, ctx, vectors, root, fault)
    assert variant == dict(fault=fault, at="H0", oracle="unchanged")
    current, reason = _changed(ctx, fault), H0[fault]
    locked = []

    def before(tx):
        assert tx.db is db and recovery._empty(db, root) == origin.control
        locked.append(workers._xid(db))

    with _observe(h0=True) as returns:
        plan = q.issue(db, origin.raw, current, origin.keys, locked_check=before)
    assert [name for name, _ in returns] == ["plan_t1", "commit_intent", "issue"]
    assert all(result is plan for _, result in returns)
    assert plan.verdict == Verdict((reason,))
    assert plan.issuance is plan.reservation is plan.binding_hash is plan.replay_id is None
    event = decode(plan.decision, "RiskDecision")
    risk, intent = event["payload"], decode(origin.raw, "OrderIntent")
    assert (event["event_id"], risk["decision_id"]) == (origin.keys.event_id, origin.keys.decision_id)
    assert event["causation_id"] == intent["event_id"] and risk["evaluated_at"] == ctx.now
    assert all(risk[k] == intent["payload"][k] for k in ("intent_id", "intent_hash"))
    assert risk["allowed"] is False and risk["reason_codes"] == [reason]
    assert not {"authorization_id", "reservation_id", "reserved_amount"}.intersection(risk)

    xid, = locked
    with connect(origin.schema) as reader, reader.transaction():
        tx = store.committed(reader)
        assert recovery._database(reader) == origin.database and recovery._status(reader, xid) == "committed"
        owner = prior._owner(xid)
        assert prior._sample(reader, current, "S22_QUOTE")[0] == owner
        state, initial = origin.control[3], origin.control[5]
        snapshot = dict(state=state, contents=initial, additions=[])
        fingerprint = digest([1, "T1", reason, initial, snapshot])
        assert reader.execute("SELECT xmin::text,* FROM oms_audit").fetchall() == [
            (owner, 1, "T1", reason, initial, fingerprint, snapshot)]
        assert reader.execute("SELECT xmin::text,* FROM oms_control").fetchall() == [
            (owner, *SCOPE, state, 1, fingerprint, False)]
        assert not tx.facts and tx.state == state
        for table in ("intake", "event_key", "delivery", "inbox", "outbox"):
            assert not reader.execute(f"SELECT 1 FROM data01.{table} LIMIT 1").fetchall(), table
        recovery._no_dispatch(reader, root)
        _economics(tx, oracle, current.portfolio, t1=xid, verdict=asdict(plan.verdict), decision=event,
                   session=asdict(current.session), portfolio_at=current.portfolio.as_of,
                   entitled=current.entitled, key=intent["payload"]["idempotency_key"], audit=fingerprint)


def test_s22_h2_unknown_broker_health(db, ctx, vectors, tmp_path):
    root = tmp_path / "only-source" / "gateway"
    variant, oracle, origin, ctx = _start(db, ctx, vectors, root, "unknown_broker_health")
    assert variant == dict(fault="unknown_broker_health", at="H2", connected="UNKNOWN", oracle="held_ready")
    directory = root.parent.stat()
    locked = []

    def before(tx):
        assert tx.db is db
        locked.append((workers._xid(db), prior._ready(tx, origin, ctx, pair, q.LEASE, root, directory)))

    with _observe(h0=False) as returns:
        pair = prior._intake(db, root, origin, ctx, None, oracle, q.LEASE)
        plan, t1, received = pair
        live = replace(ctx, connected=variant["connected"])
        with pytest.raises(q.ClaimDenied) as caught:
            q.claim(db, origin.raw, live, plan, before_claim=before)
    denied = caught.value
    assert [name for name, _ in returns] == ["plan_t1", "recheck"]
    assert returns[0][1] is plan and returns[1][1] is denied.verdict
    assert denied.verdict == Verdict(("HEALTH_UNKNOWN",))
    assert denied.current.connected == "UNKNOWN" and denied.current.healthy is denied.current.reconciled is True
    # The health refusal precedes the dispatch ownership checks. Exclude a
    # second blocker on that same captured fence without performing a new claim.
    assert dispatch._original(decode(origin.raw, "OrderIntent"), denied.current, plan, denied.fence)
    assert dispatch._owner("T2", denied.current, denied.fence, q.LEASE, ctx.now)
    (xid, ready), = locked
    with connect(origin.schema) as reader, reader.transaction():
        tx = store.committed(reader)
        assert recovery._database(reader) == origin.database and recovery._status(reader, xid) == "aborted"
        assert prior._ready(tx, origin, ctx, pair, q.LEASE, root, directory) == ready
        _economics(tx, oracle, ctx.portfolio, t1=t1, receive=received, aborted_t2=xid,
                   connected=denied.current.connected, verdict=asdict(denied.verdict))
