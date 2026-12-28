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


def _expect(ok, reason, *details):
    if not ok:
        from tests.acceptance.simulator.qa03_s22_csl import Violation
        raise Violation(reason, *details)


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
    return variant, fixture["oracles"][variant["oracle"]], origin, ctx, fixture


@contextmanager
def _observe(*, h0, case="S22", rechecks=None):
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
        if event == "call" and rechecks is not None and code is dispatch.recheck.__code__:
            rechecks.append((frame.f_back.f_locals.get("tx"), dict(frame.f_locals)))
        if event == "return" and code in decisions:
            returns.append((code.co_name, value))

    assert sys.getprofile() is None, "THREAD_OBSERVER_BUSY"
    sys.setprofile(observe)
    try:
        yield returns
        if case == "S22":
            _expect(not any(calls.values()), "S22_UNEXPECTED_ENTRIES", calls)
        q.emit(f"{case}_THREAD_ENTRIES", counts=calls)
        assert sys.getprofile() is observe and not any(calls.values()), calls
    finally:
        if sys.getprofile() is observe:
            sys.setprofile(None)


def _economics(tx, oracle, portfolio, **evidence):
    expected = oracle.copy()
    counts = [expected.pop(key) for key in ("calls", "submissions", "ledger_business_events")]
    assert counts == [0, 0, 0]
    _expect(not set(tx.facts).intersection(("qa03_spend", "attempt", "attempt_hash", "consumed_by", "mapping")),
            "S22_UNEXPECTED_DISPATCH")
    observed = dict(cash=amount(portfolio.cash_cents), position=str(portfolio.shares),
                    reserved=amount(tx.state["reserved"]), releases=len(tx.facts.get("release", {})))
    _expect(observed == expected, "S22_ECONOMICS")
    q.emit("S22_READBACK", opening_and_oms=observed, expected_csl=counts, independent_event="S22_CSL",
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
    from tests.acceptance.simulator.qa03_s22_csl import Window

    root = tmp_path / "only-source" / "gateway"
    variant, oracle, origin, ctx, fixture = _start(db, ctx, vectors, root, fault)
    assert variant == dict(fault=fault, at="H0", oracle="unchanged")
    current, reason = _changed(ctx, fault), H0[fault]
    window = Window(db, root, fixture, origin, variant, current, reason)
    with window.after("H0_REFUSED", 1):
        _refuse(db, origin, current, reason, oracle, window)
    assert window.observed == ["INITIAL", "H0_REFUSED"]


def _refuse(db, origin, current, reason, oracle, window, *, readback=connect):
    with _observe(h0=True) as returns:
        plan = q.issue(db, origin.raw, current, origin.keys, locked_check=window.capture)
    assert [name for name, _ in returns] == ["plan_t1", "commit_intent", "issue"]
    assert all(result is plan for _, result in returns)
    _expect(plan.verdict == Verdict((reason,)), "S22_H0_VERDICT")
    _expect(plan.issuance is plan.reservation is plan.binding_hash is plan.replay_id is None,
            "S22_UNEXPECTED_GRANT")
    event = decode(plan.decision, "RiskDecision")
    risk, intent = event["payload"], decode(origin.raw, "OrderIntent")
    assert (event["event_id"], risk["decision_id"]) == (origin.keys.event_id, origin.keys.decision_id)
    assert event["causation_id"] == intent["event_id"] and risk["evaluated_at"] == current.now
    assert all(risk[k] == intent["payload"][k] for k in ("intent_id", "intent_hash"))
    _expect(risk["allowed"] is False and risk["reason_codes"] == [reason], "S22_DECISION")
    _expect(not {"authorization_id", "reservation_id", "reserved_amount"}.intersection(risk),
            "S22_DECISION_GRANT")
    window.decision = plan.decision

    xid = window.xid
    with readback(origin.schema) as reader, reader.transaction():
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
        window.check_refusal(reader, "first")
        _economics(tx, oracle, current.portfolio, t1=xid, verdict=asdict(plan.verdict), decision=event,
                   session=asdict(current.session), portfolio_at=current.portfolio.as_of,
                   entitled=current.entitled, key=intent["payload"]["idempotency_key"], audit=fingerprint)


def _control(db, ctx, vectors, tmp_path):
    from tests.acceptance.simulator.qa03_s22_csl import Window

    scans = []

    class TracedWindow(Window):
        def _finish(self, sample, error):
            value = super()._finish(sample, error)
            if sample.stage != "local":
                scans.append((sample.stage, sample.reader, sample.result(), value))
            return value

    root = tmp_path / "only-source" / "gateway"
    fault = "delayed_quote"
    variant, oracle, origin, ctx, fixture = _start(db, ctx, vectors, root, fault)
    current, reason = _changed(ctx, fault), H0[fault]
    window = TracedWindow(db, root, fixture, origin, variant, current, reason)
    return window, scans, (db, origin, current, reason, oracle, window)


def _closing_scan(window, scans, stage):
    initial, closing = scans
    assert initial[0] == "INITIAL" and initial[1] != closing[1] and closing[1] is not None
    assert closing[0] == stage and closing[2] == "EMPTY" and type(closing[3]) is int and closing[3] == 0
    assert window.last.stage == stage and window.last.counts == dict(C=0, S=0, L=None)
    assert "L" in window.last.gaps


def test_s22_observer_busy_before_issue(db, ctx, vectors, tmp_path):
    window, scans, args = _control(db, ctx, vectors, tmp_path)
    entries = []

    def existing(frame, event, value):
        if event == "call" and frame.f_code in (q.issue.__code__, q.commit_intent.__code__):
            entries.append(frame.f_code.co_name)

    assert sys.getprofile() is None
    sys.setprofile(existing)
    try:
        with pytest.raises(RuntimeError) as stopped, window.after("H0_REFUSED", 1):
            _refuse(*args)
        assert sys.getprofile() is existing
    finally:
        sys.setprofile(None)
    assert stopped.value.args[0] == "BLOCKED:S22_CSL"
    first = stopped.value.__cause__
    assert isinstance(first, AssertionError) and "THREAD_OBSERVER_BUSY" in str(first)
    assert not entries and window.xid is window.decision is None and not window.last.failures
    _closing_scan(window, scans, "H0_UNCONFIRMED")


def test_s22_refused_intake_after_read_loss(db, ctx, vectors, tmp_path, monkeypatch):
    window, scans, args = _control(db, ctx, vectors, tmp_path)
    original = q.plan_t1
    writes, reads = [], []
    lost = ConnectionError("S22_FIRST_READ_LOST")

    def anomalous(raw, current, intake, keys):
        # Negative control only. Persist the actual denied pair under the
        # original lock, without a second plan, grant, gateway call or T4 row.
        plan = original(raw, current, intake, keys)
        assert plan.verdict == Verdict((window.reason,)) and plan.issuance is None
        xid, owner = db.execute("""
            INSERT INTO data01.intake (environment, account_id, intent, decision)
            VALUES (%s, %s, %s::jsonb, %s::jsonb)
            RETURNING pg_current_xact_id_if_assigned()::text, xmin::text
        """, (*SCOPE, raw.decode(), plan.decision.decode())).fetchone()
        assert xid == window.xid
        writes.append(owner)
        return plan

    def unavailable(schema):
        reads.append(schema)
        raise lost

    with monkeypatch.context() as patch:
        patch.setattr(q, "plan_t1", anomalous)
        with pytest.raises(AssertionError) as stopped, window.after("H0_REFUSED", 1):
            _refuse(*args, readback=unavailable)
    assert stopped.value.args[0] == "FAIL:S22_CSL" and stopped.value.__cause__ is lost
    assert reads == [window.origin.schema] and writes == [prior._owner(window.xid)]
    assert window.last.failures == ["S22_REFUSED_INTAKE"]
    assert window.last.gaps == ["L", f"attempt: {lost!r}"]
    row, = window.intakes
    assert (row["stage"], row["xid"], row["xmin"]) == ("independent", window.xid, writes[0])
    assert row["decision"] == window.origin.keys.event_id
    _closing_scan(window, scans, "H0_REFUSED")


def _h2_ready(db, ctx, vectors, tmp_path):
    from tests.acceptance.simulator.qa03_s22_csl import Window

    root = tmp_path / "only-source" / "gateway"
    variant, oracle, origin, ctx, fixture = _start(db, ctx, vectors, root, "unknown_broker_health")
    assert variant == dict(fault="unknown_broker_health", at="H2", connected="UNKNOWN", oracle="held_ready")
    window = Window(db, root, fixture, origin, variant, ctx, "HEALTH_UNKNOWN")
    with _observe(h0=False) as returns:
        pair = prior._intake(db, root, origin, ctx, None, oracle, q.LEASE, window=window)
        assert [name for name, _ in returns] == ["plan_t1"] and returns[0][1] is pair[0]
    window.ready(pair)
    return db, root, origin, ctx, pair, variant, oracle, window


def test_s22_h2_unknown_broker_health(db, ctx, vectors, tmp_path):
    args = _h2_ready(db, ctx, vectors, tmp_path)
    window = args[-1]
    with window.after("H2_DENIED", 2):
        _deny_claim(*args)
    assert window.observed == ["INITIAL", "T1_PENDING", "H2_READY", "H2_DENIED"]
    assert window.durable_consumed is False


def _deny_claim(db, root, origin, ctx, pair, variant, oracle, window):
    plan, t1, received = pair
    live = replace(ctx, connected=variant["connected"])
    locked, rechecks = [], []

    def before(tx):
        window.capture(tx)
        locked.append((tx, prior._ready(tx, origin, ctx, pair, q.LEASE, root, None, window)))

    with _observe(h0=False, rechecks=rechecks) as returns:
        try:
            q.claim(db, origin.raw, live, plan, before_claim=before)
        except q.ClaimDenied as error:
            denied = error
        else:
            _expect(False, "S22_UNEXPECTED_CLAIM")
    assert [name for name, _ in returns] == ["recheck"] and returns[0][1] is denied.verdict
    _expect(denied.verdict == Verdict(("HEALTH_UNKNOWN",)), "S22_H2_VERDICT")
    assert denied.current.connected == "UNKNOWN" and denied.current.healthy is denied.current.reconciled is True
    # HEALTH_UNKNOWN short-circuits ownership checks. Attribute the fence to
    # this locked call before using any of its attempted/consumed fields.
    (writer, ready), = locked
    (caller, actual), = rechecks
    fence = denied.fence
    if not (caller is writer and actual["stage"] == "T2" and actual["raw"] == origin.raw
            and actual["plan"] is plan and actual["ctx"] is denied.current
            and actual["fence"] is fence and actual["presented"] is q.LEASE
            and dispatch._original(decode(origin.raw, "OrderIntent"), denied.current, plan, fence)
            and fence.lease == q.LEASE and type(fence.lease.epoch) is int
            and denied.current.session.principal == q.LEASE.holder):
        raise RuntimeError("S22_FENCE_UNBOUND")
    # _owner also requires an unused grant. Do not mask a proven contradiction.
    _expect(fence.unattempted is not False
            and fence.consumed_by is fence.attempt is fence.attempt_hash is None, "S22_AUTH_CONSUMED", fence)
    assert dispatch._owner("T2", denied.current, fence, q.LEASE, ctx.now)
    xid = window.xid
    with connect(origin.schema) as reader, reader.transaction():
        tx = store.committed(reader)
        assert recovery._database(reader) == origin.database and recovery._status(reader, xid) == "aborted"
        assert prior._ready(tx, origin, ctx, pair, q.LEASE, root, None, window) == ready
        _economics(tx, oracle, ctx.portfolio, t1=t1, receive=received, aborted_t2=xid,
                   connected=denied.current.connected, verdict=asdict(denied.verdict))


@pytest.mark.parametrize("fault", ["consumed-read-loss", "foreign-work"])
def test_s22_h2_fence(db, ctx, vectors, tmp_path, monkeypatch, fault):
    from tests.acceptance.simulator.qa03_s22_csl import Violation
    from tests.core import qa03_unclaimed

    args = _h2_ready(db, ctx, vectors, tmp_path)
    window = args[-1]
    fences, reads = [], []
    bound = fault == "consumed-read-loss"

    def contradictory(*fields):
        # Change only the in-memory fence entering the real risk recheck.
        fence = dispatch.Fence(*fields)
        work = fence.work if bound else (*fence.work[:2], window.origin.keys.event_id, fence.work[3])
        result = replace(fence, work=work, consumed_by="00000000-0000-4000-8000-000000000001")
        fences.append(result)
        return result

    def independent(schema):
        reads.append(schema)
        if bound:
            raise ConnectionError("S22_DENIED_READ_LOST")
        return connect(schema)

    with monkeypatch.context() as patch:
        patch.setattr(q, "Fence", contradictory)
        patch.setattr(qa03_unclaimed, "connect", independent)
        with pytest.raises(AssertionError if bound else RuntimeError) as stopped, window.after("H2_DENIED", 2):
            _deny_claim(*args)
    fence, = fences
    assert window.xid and reads == [window.origin.schema] and window.last.stage == "H2_DENIED"
    assert window.observed == ["INITIAL", "T1_PENDING", "H2_READY"]
    assert window.last.counts == dict(C=0, S=0, L=None)
    first = stopped.value.__cause__
    if bound:
        assert stopped.value.args[0] == "FAIL:S22_CSL" and isinstance(first, Violation)
        assert first.args[0] == "S22_AUTH_CONSUMED" and first.args[1] is fence
        assert window.last.failures == ["S22_AUTH_CONSUMED"]
        assert any("connect:ConnectionError" in gap for gap in window.last.gaps)
        assert window.durable_consumed is None and "durable_consumed" in window.last.gaps
    else:
        assert stopped.value.args[0] == "BLOCKED:S22_CSL" and not window.last.failures
        assert isinstance(first, RuntimeError) and first.args == ("S22_FENCE_UNBOUND",)
        assert window.durable_consumed is False
