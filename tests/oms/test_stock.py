import json
import subprocess
import sys
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier

import psycopg
import pytest


def race(one, two):
    barrier = Barrier(2)

    def run(fn):
        barrier.wait(timeout=10)
        return fn()

    with ThreadPoolExecutor(2) as pool:
        return sorted(pool.map(run, (one, two)))


def test_three_requests_two_consumers_one_fill(trial, other):
    t, a, b = trial, trial.orders, other
    assert race(lambda: a.intake(t.request), lambda: b.intake(t.request)) == ["CREATED", "REPLAY"]
    assert a.intake(t.request) == "REPLAY"
    assert race(lambda: a.receive(t.ref), lambda: b.receive(t.ref)) == ["ACK", "ACK"]
    assert len(t.facts("receipt")) == len(t.facts("work")) == 1
    assert a.install_lease(t.lease) == "INSTALLED"
    assert race(lambda: a.dispatch(t.lease), lambda: b.dispatch(t.lease)) == ["ACCEPTED", "NOT_READY"]
    assert t.stages == ["T1", "T2", "CALL", "H3"]
    fill = t.source.match("X1", t.snap["qty"])
    assert a.notify(fill) == b.notify(fill) == "QUEUED"
    assert a.recover() == b.recover() == "FILLED"
    assert t.source.calls == t.source.submissions == len(t.facts("attempt")) == 1
    assert t.facts("consumption")[0]["consumed_by"] == t.facts("attempt")[0]["value"]["attempt_id"]
    assert t.facts("fill") == [fill["fill"]]
    assert t.state()["reserved"] == 0 and not t.facts("release")


@pytest.mark.parametrize("field", ["intent_id", "key", "quote", "route", "expires_at"])
def test_immutable_identity(trial, field):
    t = trial
    t.ready()
    changed = dict(intent_id="different", key="other", quote=t.request.quote + b" ",
                   route="HK-S" if t.route == "US-S" else "US-S", expires_at=t.case["lease_end"])
    assert t.orders.intake(replace(t.request, **{field: changed[field]})) == "INTENT_CONFLICT"
    assert t.stages == ["T1"] and t.state()["reserved"] == t.case["reserve"]


@pytest.mark.parametrize("field", ["account_id", "environment", "qty", "side", "as_of", "contract_id"])
def test_static_reference_is_not_authority(trial, field):
    t = trial
    q = json.loads(t.request.quote)
    q["snapshot"][field] = dict(account_id="B", environment="OTHER", qty=t.snap["qty"] * 2,
                                side="SELL", as_of=t.case["expires_at"], contract_id="US-P")[field]
    changed = replace(t.request, quote=json.dumps(q, sort_keys=True).encode())
    assert t.orders.intake(changed) == "APPROVAL_MISMATCH"
    assert not t.facts("outbox") and t.state()["reserved"] == t.source.calls == 0


@pytest.mark.parametrize("stage,calls", [("T1", 0), ("T2", 0), ("CALL", 0), ("H3", 1)])
def test_risk_reloaded_at_each_boundary(trial, stage, calls):
    t = trial
    t.deny = stage
    if stage == "T1":
        assert t.orders.intake(t.request) == "RISK_BLOCKED"
        assert not t.facts("origin") and t.state()["reserved"] == 0
    else:
        t.ready()
        assert t.orders.dispatch(t.lease) == ("RISK_HOLD" if stage == "T2" else "UNKNOWN")
        assert t.state()["reserved"] == t.case["reserve"] and t.state()["frozen"]
        assert t.orders.dispatch(t.lease) == "NOT_READY"
    assert t.source.calls == calls and t.source.submissions == 0


@pytest.mark.parametrize("field", ["risk_version", "reservation_id", "authorization_id", "amount_minor"])
def test_changed_grant_cannot_be_consumed(trial, field):
    t = trial
    t.ready()
    t.approval = replace(t.approval, **{field: 8 if field == "risk_version" else "wrong"})
    assert t.orders.dispatch(t.lease) == "RISK_HOLD"
    assert not t.facts("consumption") and t.source.calls == 0


def test_lease_takeover(trial, other):
    t = trial
    t.ready()
    newer = replace(t.lease, holder="worker2", epoch=2)
    assert other.install_lease(newer) == "INSTALLED"
    assert t.orders.install_lease(t.lease) == "LEASE_REGRESSED"
    assert t.orders.dispatch(t.lease) == "LEASE_INVALID"
    assert other.dispatch(newer) == "ACCEPTED"
    assert t.source.calls == 1


def test_expiry_before_attempt_closes_once(trial, other):
    t = trial
    t.ready()
    t.advance(60000)
    assert t.orders.dispatch(t.lease) == other.recover() == "CLOSED"
    assert other.dispatch(t.lease) == "NOT_READY"
    assert t.state()["reserved"] == t.source.calls == 0
    assert [r["amount_minor"] for r in t.facts("release")] == [t.case["reserve"]]


@pytest.mark.parametrize("fault", ["LOST", "CRASH"])
def test_lost_ack_cancel_race_late_callback(trial, other, fault):
    t, v = trial, trial.source
    t.ready()
    v.fault = fault
    if fault == "CRASH":
        with pytest.raises(SystemExit):
            t.orders.dispatch(t.lease)
        assert t.state()["status"] == "ATTEMPTED"
    else:
        assert t.orders.dispatch(t.lease) == "UNKNOWN"
    assert not t.facts("mapping")
    assert other.dispatch(t.lease) == "NOT_READY"
    v.cancel()
    fill = v.match("X1", t.case["partial"])
    assert other.notify(fill) == "QUEUED"
    assert t.facts("delivery")[0]["mapped"] is False
    assert other.recover() == "OPEN"
    assert t.state()["reserved"] == t.case["remaining"] and t.state()["frozen"]
    v.finish("CANCELLED")
    assert other.recover() == "CANCELLED"
    assert t.orders.notify(dict(fill, event_id="another")) == "QUEUED"
    assert t.orders.recover() == "CANCELLED"
    assert t.facts("fill") == [fill["fill"]]
    assert t.state()["reserved"] == 0
    assert [r["amount_minor"] for r in t.facts("release")] == [t.case["remaining"]]
    assert v.calls == v.submissions == 1 and v.reads == [t.ref] * 3


@pytest.mark.parametrize("fault", ["MISSING", "GAP", "CENT", "STALE", "TIMEOUT"])
def test_h7_no_partial_commit(trial, other, fault):
    t, v = trial, trial.source
    t.ready()
    assert t.orders.dispatch(t.lease) == "ACCEPTED"
    v.match("X1", t.case["partial"])
    v.finish("EXPIRED")
    v.fault = fault
    assert other.recover() == "UNKNOWN"
    assert not t.facts("confirmation") and not t.facts("fill") and not t.facts("release")
    assert t.state()["reserved"] == t.case["reserve"] and t.state()["frozen"]
    v.fault = None
    assert other.recover() == "EXPIRED"
    assert len(t.facts("fill")) == len(t.facts("release")) == 1


def test_changed_prefix_stops_release(trial):
    t = trial
    t.ready()
    assert t.orders.dispatch(t.lease) == "ACCEPTED"
    assert t.orders.recover() == "OPEN"
    t.source.rows[0]["identity"] = "rewritten"
    t.source.finish("EXPIRED")
    assert t.orders.recover() == "UNKNOWN"
    assert not t.facts("release") and t.state()["reserved"] == t.case["reserve"]


def test_late_reversed_callbacks(trial):
    t = trial
    t.ready()
    assert t.orders.dispatch(t.lease) == "ACCEPTED"
    x = t.source.match("X1", t.case["partial"])
    y = t.source.match("X2", t.snap["qty"] - t.case["partial"])
    for cb in (y, x, y, x):
        assert t.orders.notify(cb) == "QUEUED"
    assert t.orders.recover() == "FILLED"
    assert t.facts("fill") == [x["fill"], y["fill"]]
    assert t.state()["reserved"] == 0


def test_empty_after_attempt_never_resends_or_resets_timer(trial, other):
    t, v = trial, trial.source
    t.ready()
    v.fault = "BEFORE"
    assert t.orders.dispatch(t.lease) == "UNKNOWN"
    assert other.recover() == "UNKNOWN"
    assert other.intake(replace(t.request, intent_id="next", key="new")) == "ACCOUNT_BUSY"
    t.advance(29999)
    assert other.recover() == "UNKNOWN"
    t.advance(30000)
    assert t.orders.recover() == other.recover() == "NEEDS_REVIEW"
    t.advance(60001)
    assert other.dispatch(t.lease) == "NOT_READY"
    assert t.state()["reserved"] == t.case["reserve"] and t.state()["since"] == t.start
    assert v.reads == [t.ref] * 2 and v.calls == 1 and v.submissions == 0
    assert len(t.facts("attempt")) == len(t.facts("consumption")) == 1
    assert not t.facts("release")


@pytest.mark.parametrize("kind", ["receipt", "work", "attempt", "consumption", "outbox"])
@pytest.mark.parametrize("field", [None, "environment", "account_id", "route", "intent_id",
                                  "authorization_id"])
def test_startup_detects_missing_or_rebound_fact(trial, other, kind, field):
    t = trial
    t.ready()
    if kind in ("attempt", "consumption"):
        t.source.fault = "LOST"
        assert t.orders.dispatch(t.lease) == "UNKNOWN"
    if field:
        t.db.execute("UPDATE oms_fact SET body=body || jsonb_build_object(%s::text,'wrong') "
                     "WHERE kind=%s", (field, kind))
    else:
        t.db.execute("DELETE FROM oms_fact WHERE kind=%s", (kind,))
    assert other.recover() == "HISTORY_DAMAGED"
    assert t.db.execute("SELECT damaged FROM oms_control").fetchone() == (True,)
    assert t.orders.dispatch(t.lease) == t.orders.receive(t.ref) == "HISTORY_DAMAGED"
    assert t.state()["reserved"] == t.case["reserve"] and not t.facts("release")


@pytest.mark.parametrize("stop", ["outbox", "work", "attempt", "confirmation"])
def test_atomic_rollback(trial, other, stop):
    t, o = trial, trial.orders
    t.db.execute(f"ALTER TABLE oms_fact ADD CONSTRAINT interrupt CHECK(kind <> '{stop}')")
    if stop == "outbox":
        with pytest.raises(psycopg.errors.CheckViolation):
            o.intake(t.request)
        assert other.recover() == "EMPTY" and not t.facts("origin")
    elif stop == "work":
        assert o.intake(t.request) == "CREATED"
        with pytest.raises(psycopg.errors.CheckViolation):
            o.receive(t.ref)
        assert other.recover() == "PENDING" and not t.facts("receipt")
    elif stop == "attempt":
        t.ready()
        with pytest.raises(psycopg.errors.CheckViolation):
            o.dispatch(t.lease)
        assert other.recover() == "READY" and not t.facts("consumption")
    else:
        t.ready()
        assert o.dispatch(t.lease) == "ACCEPTED"
        t.source.match("X1", t.case["partial"])
        with pytest.raises(psycopg.errors.CheckViolation):
            o.recover()
        assert not t.facts("fill") and t.state()["reserved"] == t.case["reserve"]
        t.db.execute("ALTER TABLE oms_fact DROP CONSTRAINT interrupt")
        assert other.recover() == "OPEN"
        assert len(t.facts("fill")) == 1
    assert t.source.calls == int(stop == "confirmation")


def test_nested_transaction_cannot_ack(trial):
    with trial.db.transaction(), pytest.raises(RuntimeError, match="OUTER_TRANSACTION"):
        trial.orders.receive(trial.ref)


class Disconnect:
    """Drop only the commit reply. Another connection can see the committed facts."""
    def __init__(self, db, after):
        self.db, self.after = db, after

    def __getattr__(self, name):
        return getattr(self.db, name)

    @contextmanager
    def transaction(self):
        with self.db.transaction():
            yield
        self.after -= 1
        if not self.after:
            raise psycopg.OperationalError("commit reply lost")


@pytest.mark.parametrize("step", ["RECEIVE", "T2", "CALL"])
def test_uncertain_commit_rereads_both_sides(trial, other, step):
    t = trial
    uncertain = t.open(Disconnect(t.db, 2 if step == "CALL" else 1))
    if step == "RECEIVE":
        assert t.orders.intake(t.request) == "CREATED"
        assert uncertain.receive(t.ref) == "COMMIT_UNKNOWN/READY"
        assert other.receive(t.ref) == "ACK"
    else:
        t.ready()
        if step == "T2":
            assert uncertain.dispatch(t.lease) == "COMMIT_UNKNOWN/UNKNOWN"
            assert t.state()["reserved"] == t.case["reserve"] and t.state()["frozen"]
        else:
            assert uncertain.dispatch(t.lease) == "COMMIT_UNKNOWN/OPEN"
            assert len(t.facts("mapping")) == 1
        assert t.source.reads == [t.ref]
        assert other.dispatch(t.lease) == "NOT_READY"
    assert t.facts("receipt") == t.facts("work") and len(t.facts("work")) == 1
    assert t.source.calls == int(step == "CALL")


def test_new_process_cannot_recreate_lost_source(trial, tmp_path):
    t = trial
    t.ready()
    log = tmp_path / "source.json"
    # Kill the caller after the independent local source accepted, before T3.
    child = subprocess.run([sys.executable, "-c", """
import json, os, sys
sys.path.insert(0, 'tests/oms')
from conftest import Trial, connect
schema, route, log = sys.argv[1:]
t = Trial(route, connect(schema))
submit = t.source.submit
def crash(ticket, guard):
    submit(ticket, guard)
    with open(log, 'x') as f:
        json.dump([ticket, t.source.calls, t.source.submissions], f)
        f.flush()
        os.fsync(f.fileno())
    os._exit(37)
t.source.submit = crash
t.orders.dispatch(t.lease)
""", t.schema, t.route, str(log)], check=False)
    assert child.returncode == 37
    ticket, calls, submissions = json.loads(log.read_bytes())
    assert calls == submissions == 1 and ticket["attempt"] == t.facts("attempt")[0]["value"]
    assert t.state()["status"] == "ATTEMPTED"
    assert t.orders.recover() == "UNKNOWN"
    assert t.orders.dispatch(t.lease) == "NOT_READY"
    assert t.source.calls == 0 and not t.facts("release")
    t.advance(30000)
    assert t.orders.recover() == "NEEDS_REVIEW"


def test_authenticated_alias_conflict_stops_handoff(trial):
    t = trial
    t.ready()
    assert t.orders.dispatch(t.lease) == "ACCEPTED"
    first = t.source.match("X1", t.case["partial"])
    second = t.source.match("X2", t.snap["qty"] - t.case["partial"])
    assert t.orders.notify(first) == "QUEUED"
    assert t.orders.notify(dict(second, report_id=first["report_id"])) == "QUARANTINE"
    assert t.orders.recover() == "NEEDS_REVIEW"
    assert len(t.facts("conflict")) == 1 and not t.facts("fill")
    assert t.state()["reserved"] == t.case["reserve"] and t.state()["frozen"]


def test_wrong_order_even_with_full_pages(trial):
    t = trial
    t.ready()
    t.source.fault = "LOST"
    assert t.orders.dispatch(t.lease) == "UNKNOWN"
    t.source.accepted.ticket["authorization_id"] = "wrong"
    assert t.orders.recover() == "UNKNOWN"
    assert not t.facts("mapping") and t.state()["reserved"] == t.case["reserve"]


def test_new_source_with_replayed_cut_cannot_release(trial):
    t = trial
    t.ready()
    t.source.fault = "LOST"
    assert t.orders.dispatch(t.lease) == "UNKNOWN"
    t.source.finish("REJECTED")
    t.source.instance_id = "replacement"
    assert t.orders.recover() == "UNKNOWN"
    assert not t.facts("release") and t.state()["reserved"] == t.case["reserve"]


def test_clock_lost_after_attempt(trial):
    t = trial
    t.ready()
    readings = iter([t.start, None])
    t.orders.clock = lambda: next(readings)
    assert t.orders.dispatch(t.lease) == "UNKNOWN"
    assert t.state()["reserved"] == t.case["reserve"] and t.source.calls == 0
    assert t.orders.dispatch(t.lease) == "NOT_READY"


def test_previously_accepted_rejection_needs_complete_proof(trial):
    t = trial
    t.ready()
    assert t.orders.dispatch(t.lease) == "ACCEPTED"
    t.source.finish("REJECTED")
    t.source.fault = "MISSING"
    assert t.orders.recover() == "UNKNOWN"
    assert not t.facts("release")
    t.source.fault = None
    assert t.orders.recover() == t.orders.recover() == "REJECTED"
    assert [r["amount_minor"] for r in t.facts("release")] == [t.case["reserve"]]
