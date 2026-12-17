"""Regressions for independent recovery review. Each trial runs in both markets."""

from copy import deepcopy
from dataclasses import replace

import psycopg
import pytest


def unchanged(trial):
    state = trial.state()
    assert state["frozen"] and state["watermark"] == 0
    assert state["reserved"] == trial.case["reserve"]
    assert not any(trial.facts(k) for k in ("mapping", "fill", "confirmation", "release"))
    assert trial.orders.dispatch(trial.lease) == "NOT_READY"


@pytest.mark.parametrize("mode", ["fresh", "cached", "stale", "old_revision", "rewrite", "no_head"])
def test_source_append_after_local_rollback(trial, other, mode):
    t, s = trial, trial.source
    t.ready()
    s.fault = "LOST"
    assert t.orders.dispatch(t.lease) == "UNKNOWN"
    s.fault = None
    s.cancel()
    s.match("X1", t.case["partial"])
    s.finish("CANCELLED")
    t.db.execute("ALTER TABLE oms_fact ADD CONSTRAINT interrupt CHECK(kind <> 'confirmation')")
    with pytest.raises(psycopg.errors.CheckViolation):
        t.orders.recover()
    t.db.execute("ALTER TABLE oms_fact DROP CONSTRAINT interrupt")
    assert s.rows[-1]["position"] == 10 and s.rows[-1]["content"] == 6
    assert not any(t.facts(k) for k in ("mapping", "fill", "confirmation", "release"))
    old = s.project(6)
    query = s.query

    def retry(ref, revision):
        if mode == "cached":
            assert s.complete(ref, old, revision)
            return old
        if mode == "rewrite":
            s.rows[0]["identity"] = "changed during query"
        current = query(ref, revision)
        return old if mode in ("stale", "old_revision") else current

    s.query = retry
    if mode == "old_revision":
        assert other.receive(t.ref) == "ACK"
    if mode == "no_head":
        s.head = lambda ref: None
    if mode == "fresh":
        assert other.recover() == "CANCELLED"
        assert t.state()["watermark"] == 11 and s.rows[-1]["content"] == 6
        assert other.recover() == "CANCELLED"
        assert [x["amount_minor"] for x in t.facts("release")] == [t.case["remaining"]]
        assert len(t.facts("fill")) == 1
    else:
        assert other.recover() == "UNKNOWN"
        unchanged(t)
    assert s.calls == s.submissions == 1


def hint(trial, position, execution="X1"):
    s = trial.source
    fill = dict(ticket=s.accepted.ticket, order_id="O1", execution_id=execution, position=position,
                qty_delta=trial.case["partial"], price_minor=trial.snap["price_minor"],
                side="BUY", currency=trial.case["currency"], unit="SHARE", fee_minor=0)
    s.fills.append(fill)
    try:
        cb = dict(event_id="E" + execution, report_id="M" + execution, fill=deepcopy(fill))
        assert trial.orders.notify(cb) == "QUEUED"
        return cb
    finally:
        s.fills.pop()


@pytest.mark.parametrize("early", [True, False])
def test_first_covering_barrier_survives_replay(trial, other, early):
    t, s = trial, trial.source
    t.ready()
    s.fault = "LOST"
    assert t.orders.dispatch(t.lease) == "UNKNOWN"
    s.fault = None
    s.cancel()
    if early:
        first = hint(t, 9)
        assert t.orders.recover() == "UNKNOWN"
        assert t.facts("delivery")[0]["revision"] == 6
        assert s.rows[-1]["content"] == 7
    else:
        assert t.orders.recover() == "OPEN"
    assert s.rows[-1]["position"] == 8
    actual = s.match("X1", t.case["partial"])
    if early:
        assert first == actual
    for _ in range(10):
        assert other.notify(actual) == "QUEUED"
    s.finish("CANCELLED")
    if early:
        assert other.recover() == t.orders.recover() == "UNKNOWN"
        unchanged(t)
    else:
        assert other.recover() == "CANCELLED"
        assert t.orders.notify(actual) == "QUEUED"
        assert t.orders.recover() == "CANCELLED"
        assert len(t.facts("fill")) == len(t.facts("release")) == 1


def test_later_hint_cannot_use_another_executions_boundary(trial, other):
    t, s = trial, trial.source
    t.ready()
    assert t.orders.dispatch(t.lease) == "ACCEPTED"
    first = s.match("X1", t.snap["qty"] - t.case["partial"])
    assert t.orders.notify(first) == "QUEUED"
    assert t.orders.recover() == "OPEN"
    assert t.state()["watermark"] == 9
    early = hint(t, 11, "X2")
    assert t.orders.recover() == "UNKNOWN"
    actual = s.match("X2", t.case["partial"])
    assert actual == early
    assert other.notify(actual) == "QUEUED"
    assert other.recover() == "UNKNOWN"
    assert t.state()["watermark"] == 9 and t.state()["frozen"]
    assert t.state()["reserved"] == t.snap["price_minor"] * t.case["partial"]
    assert t.facts("fill") == [first["fill"]] and not t.facts("release")


@pytest.mark.parametrize("mode", ["claim", "expiry", "revoked"])
@pytest.mark.parametrize("fault", ["orphan", "timeout", "missing_orders", "mapping", "outcome"])
def test_incomplete_terminal_never_consumes_or_releases(trial, mode, fault):
    t, s = trial, trial.source
    t.ready()
    if fault == "orphan":
        for i in range(6):
            s.append("MARKER", str(i), None)
        s.append("ACCEPTED", t.ref, {"position": 7})
    elif fault == "timeout":
        s.fault = "TIMEOUT"
    elif fault == "missing_orders":
        s.orders = None
    elif fault == "mapping":
        s.mappings = ((t.ref, "O1"),)
    else:
        s.accepted = object()
    if mode == "expiry":
        t.advance(60000)
    if mode == "revoked":
        t.orders.observe = lambda *args: replace(t.observe(*args), revoked=True, passed=False)
    assert t.orders.dispatch(t.lease) == "RISK_HOLD"
    assert not t.facts("attempt") and not t.facts("consumption")
    assert s.calls == s.submissions == 0
    unchanged(t)


@pytest.mark.parametrize("stage", ["CALL", "H3"])
def test_terminal_read_repeated_at_each_stage(trial, stage):
    t, s = trial, trial.source
    t.ready()

    def observe(where, fence, presented):
        if where == stage:
            s.mappings = None
        return t.observe(where, fence, presented)

    t.orders.observe = observe
    assert t.orders.dispatch(t.lease) == "UNKNOWN"
    assert len(t.facts("attempt")) == len(t.facts("consumption")) == 1
    assert s.calls == int(stage == "H3") and s.submissions == 0
    unchanged(t)


@pytest.mark.parametrize("field", ["generation", "instance_id"])
@pytest.mark.parametrize("after", [False, True])
def test_replacement_never_queried(trial, other, field, after):
    t, s = trial, trial.source
    t.ready()
    if after:
        s.fault = "LOST"
        assert t.orders.dispatch(t.lease) == "UNKNOWN"
    previous = list(s.terminal_reads)
    setattr(s, field, "replacement")
    if after:
        assert other.recover() == "UNKNOWN"
    else:
        assert other.dispatch(t.lease) == "RISK_HOLD"
    assert s.calls == int(after) and not s.reads and s.terminal_reads == previous
    unchanged(t)


@pytest.mark.parametrize("takeover", [False, True])
@pytest.mark.parametrize("lost_source", [False, True])
def test_first_unknown_time_survives_lease_change(trial, other, takeover, lost_source):
    t, s = trial, trial.source
    t.ready()
    s.fault = "CRASH"
    with pytest.raises(SystemExit):
        t.orders.dispatch(t.lease)
    assert t.state()["status"] == "ATTEMPTED"
    s.fault = "TIMEOUT"
    if lost_source:
        s.instance_id = "replacement"
    t.advance(20000)
    if takeover:
        assert other.install_lease(replace(t.lease, holder="new", epoch=2)) == "UNKNOWN"
    for ms in (20000, 29999, 30000, 30001, 49999, 50000):
        t.advance(ms)
        assert other.recover() == ("UNKNOWN" if ms < 30000 else "NEEDS_REVIEW")
        assert t.state()["since"] == t.start
        expected = 0 if lost_source else (1 if ms == 20000 else 2)
        assert len(s.reads) == expected
        assert len(t.facts("attempt")) == len(t.facts("consumption")) == 1
        unchanged(t)
    assert s.calls == s.submissions == 1
