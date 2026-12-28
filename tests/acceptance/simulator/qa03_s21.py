"""S21 local restart and account checks. Independent O1/O5/O6 remain open."""

import json
from contextlib import contextmanager
from dataclasses import asdict
from hashlib import sha256

import pytest

from backend.core.contracts import SCOPE, cents
from backend.oms import store
from tests.acceptance.simulator import qa03_s05 as recovery
from tests.acceptance.simulator import qa03_s06 as workers
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.oms.conftest import connect
from tests.risk.conftest import ctx, vectors  # noqa: F401
from tests.simulator import qa03_startup as startup


def _snapshot(database, original, root, sessions, point, values, failures, gaps):
    session = None
    stage = "identity"
    try:
        with connect(database[3]) as reader:
            with reader.transaction():
                assert recovery._database(reader) == database
                candidate = workers._session(reader)
                candidate.verify(database, reader.info.backend_pid)
                assert candidate not in sessions
                sessions.add(candidate)
                session = candidate
                stage = "committed"
                tx = store.committed(reader)
                # Keep each bound value before any further query or context exit.
                values["reserved"] = tx.state.get("reserved")
                values["releases"] = len(tx.facts.get("release", {}))
                stage = "recheck"
                try:
                    assert recovery._empty(reader, root) == original
                except AssertionError:
                    failures.append(f"{point}.empty_state_changed")
                stage = "transaction_exit"
            stage = "disconnect"
    except Exception as error:
        if stage == "committed" and error.args == ("HISTORY_DAMAGED",):
            failures.append(f"{point}.history_damaged")
        gaps.append(f"{point}.{stage}.{type(error).__name__}")
    return session


def _differences(point, values, expected, history, failures, gaps):
    delta = {}
    for key, baseline in expected.items():
        value = values.get(key)
        if type(value) is not int or (key == "releases" and value < 0):
            gaps.append(f"{point}.{key}")
            continue
        if history:
            delta[key] = value - history[-1][key]
        if value != baseline or delta.get(key):
            failures.append(f"{point}.{key}")
    history.append(values)
    return delta


def _startup(phase, wire, variant, failures, gaps):
    reports = []
    expected = dict(result=variant["sequence"][-1], sequence=variant["sequence"],
                    initializations=variant["initializations"])

    def retain(actual, sequence, count):
        # #80 invokes this after matching the PID and before closing the pipe.
        reports.append((actual, sequence, count))
        for (field, target), value in zip(expected.items(), reports[-1], strict=True):
            if type(value) is not type(target) or (field == "initializations" and value < 0):
                gaps.append(f"{phase}.{field}")
            elif value != target:
                failures.append(f"{phase}.{field}")
        q.emit(phase, variant=variant["name"], input_sha256=sha256(wire).hexdigest(),
               result=actual, sequence=sequence, initializations=count, scope="child-thread",
               failures=failures.copy(), unknown=gaps.copy())

    try:
        returned = startup._generation(wire, on_report=retain)
        assert reports == [returned]
    except Exception as error:
        if not reports:
            gaps.extend(f"{phase}.{field}" for field in expected)
        status = error.exitcode if isinstance(error, startup.GenerationError) else None
        if status is None:
            gaps.append(f"{phase}.exit")
        error.add_note(f"{phase}.exit={status if status is not None else 'UNKNOWN'}")
        raise
    q.emit(phase + ".exit", exitcode=0, scope="direct-child")


def _require_local(failures, gaps):
    if failures or gaps:
        pytest.fail(f"{'FAIL' if failures else 'UNKNOWN'}:S21 violations={failures} UNKNOWN={gaps}")


@pytest.mark.parametrize("name", startup.NAMES, ids=startup.NAMES)
def test_s21_restart_account(db, ctx, tmp_path, name):
    _exercise(db, ctx, tmp_path, name)


def _exercise(db, ctx, tmp_path, name):
    raw = q.INPUT.read_bytes()
    assert sha256(raw).hexdigest() == q.CHECKSUM == startup.INPUT_SHA
    fixture = json.loads(raw)
    spec, = (s for s in fixture["scenarios"] if s["id"] == "S21")
    assert spec["input"] == "configuration" and spec["oracle"] == "unchanged"
    oracle = fixture["oracles"][spec["oracle"]]
    expected = dict(cash=cents(oracle["cash"]), position=int(oracle["position"]),
                    portfolio_reserved=cents(oracle["reserved"]), reserved=cents(oracle["reserved"]),
                    releases=oracle["releases"])
    database = recovery._database(db)
    root = tmp_path / "gateway"
    original = recovery._empty(db, root)
    sessions = {workers._session(db)}
    history, failures, gaps = [], [], []
    q.emit("S21", variant=name, fixture=q.CHECKSUM, database=database, control_xmin=original[0],
           expected_csl=[oracle[k] for k in ("calls", "submissions", "ledger_business_events")],
           independent_csl=dict(C="UNKNOWN", S="UNKNOWN", L="UNKNOWN"),
           o5=dict(attempts="UNKNOWN", successes="UNKNOWN", tree_drain="UNKNOWN"),
           independent_account="UNKNOWN", effective_flags="UNKNOWN", acceptance="UNKNOWN")

    def check(point):
        book = ctx.portfolio
        for key in ("live_enabled", "allow_options"):
            flag = getattr(ctx.session.boundary, key, None)
            if flag is True:
                failures.append(f"{point}.{key}")
            elif flag is not False:
                gaps.append(f"{point}.{key}")
        values = {}
        if book.scope != SCOPE or book.currency != "USD":
            gaps.append(f"{point}.portfolio_identity")
        else:
            if book.complete is not True:
                gaps.append(f"{point}.portfolio_complete")
            if book.outstanding:
                failures.append(f"{point}.outstanding")
            values.update(cash=book.cash_cents, position=book.shares, portfolio_reserved=book.reserved_cents)
        reader = _snapshot(database, original, root, sessions, point, values, failures, gaps)
        delta = _differences(point, values, expected, history, failures, gaps)
        q.emit(point, variant=name, reader=asdict(reader) if reader else "UNKNOWN",
               local=values, delta=delta or None, failures=failures.copy(), unknown=gaps.copy())

    _cycle(name, check, failures, gaps)
    assert len(history) == 4 and len(sessions) == 5


def _cycle(name, check, failures, gaps):
    for phase in ("start", "restart"):
        envelope, variant = startup._case(name)
        wire = q.wire(envelope)
        if phase == "start":
            first = wire
        else:
            assert wire == first
        check(phase + ".before")
        _require_local(failures, gaps)
        try:
            _startup(phase, wire, variant, failures, gaps)
        except Exception as error:
            # A missing child report cannot authorize restart. Still inspect the book.
            try:
                check(phase + ".after")
            except Exception as read_error:
                gaps.append(f"{phase}.after.{type(read_error).__name__}")
                error.add_note(f"{phase}.after: {read_error!r}")
            grade = "FAIL" if failures else "UNKNOWN" if gaps else "STOP"
            error.add_note(f"{grade}:S21 violations={failures} UNKNOWN={gaps}")
            raise
        check(phase + ".after")
        _require_local(failures, gaps)


@pytest.mark.parametrize("fault", ["recheck", "transaction_exit"])
def test_s21_retained_reserve(db, tmp_path, monkeypatch, fault):
    """Separate disposable control. Never change a launch node's account."""
    database = recovery._database(db)
    root = tmp_path / "gateway"
    original = recovery._empty(db, root)
    sessions = {workers._session(db)}
    before, after = {}, {}
    failures, gaps, history = [], [], []
    expected = dict(reserved=0, releases=0)
    _snapshot(database, original, root, sessions, "start.before", before, failures, gaps)
    _differences("start.before", before, expected, history, failures, gaps)
    assert before == expected and not failures and not gaps
    with store.locked(db, "S21_CONTROL") as tx:
        tx.state["reserved"] = 100

    def lost_recheck(reader, path):
        raise ConnectionError("S21_RECHECK")

    transaction = type(db).transaction

    @contextmanager
    def lost_exit(reader):
        with transaction(reader):
            yield
            raise ConnectionError("S21_TRANSACTION_EXIT")

    with monkeypatch.context() as patch:
        if fault == "recheck":
            patch.setattr(recovery, "_empty", lost_recheck)
        else:
            patch.setattr(type(db), "transaction", lost_exit)
        session = _snapshot(database, original, root, sessions, "start.after", after, failures, gaps)
    delta = _differences("start.after", after, expected, history, failures, gaps)
    assert session in sessions and len(sessions) == 3
    assert after == delta == dict(reserved=100, releases=0)
    assert failures == (["start.after.empty_state_changed"] if fault == "transaction_exit" else []) + [
        "start.after.reserved"]
    assert gaps == [f"start.after.{fault}.ConnectionError"]
    with pytest.raises(pytest.fail.Exception) as stopped:
        _require_local(failures, gaps)
    assert str(stopped.value) == f"FAIL:S21 violations={failures} UNKNOWN={gaps}"


@pytest.mark.parametrize("mismatch", [False, True], ids=["wrong-return-nonzero", "pid-mismatch"])
def test_s21_stop_after_report(db, ctx, tmp_path, monkeypatch, mismatch):
    """Exercise the acceptance callback and stop boundary with #80's control child."""
    observations = []
    emit = q.emit

    def observe(step, **fields):
        observations.append((step, fields))
        emit(step, **fields)

    def control(wire, *, on_report):
        return startup._spawn(startup._control_child, mismatch, on_report)

    monkeypatch.setattr(startup, "_generation", control)
    monkeypatch.setattr(q, "emit", observe)
    with pytest.raises(startup.GenerationError) as caught:
        _exercise(db, ctx, tmp_path, "positive")
    steps = [step for step, _ in observations]
    assert steps == ["S21", "start.before"] + ([] if mismatch else ["start"]) + ["start.after"]
    before, after = observations[1][1], observations[-1][1]
    assert before["reader"] != after["reader"] and before["local"] == after["local"]
    assert after["delta"] == dict(cash=0, position=0, portfolio_reserved=0, reserved=0, releases=0)
    failures, gaps = after["failures"], after["unknown"]
    error = caught.value
    if mismatch:
        assert error.args == ("S21_PID_MISMATCH",) and error.exitcode == 0
        assert failures == [] and gaps == ["start.result", "start.sequence", "start.initializations"]
        grade = "UNKNOWN"
    else:
        assert error.args == ("S21_CHILD_EXIT",) and error.exitcode == 7
        report = observations[2][1]
        assert report["result"] == "CONFIG_UNSAFE" and report["initializations"] == 1
        assert report["sequence"] == ["ALLOW_OFFLINE", "LOCAL_SIM/in_process", "CONFIG_UNSAFE"]
        assert failures == ["start.result", "start.sequence"] and not gaps
        grade = "FAIL"
    assert error.__notes__ == [f"start.exit={error.exitcode}",
                               f"{grade}:S21 violations={failures} UNKNOWN={gaps}"]
