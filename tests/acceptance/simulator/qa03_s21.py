"""S21 local restart and account checks. Independent O1/O5/O6 remain open."""

import json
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


def _snapshot(database, original, root, sessions, point, failures):
    with connect(database[3]) as reader, reader.transaction():
        assert recovery._database(reader) == database
        session = workers._session(reader)
        session.verify(database, reader.info.backend_pid)
        assert session not in sessions
        sessions.add(session)
        try:
            tx = store.committed(reader)
        except ValueError as error:
            if error.args == ("HISTORY_DAMAGED",):
                failures.append(f"{point}.history_damaged")
            raise
        # Pin the entire initial control row, including xmin and fingerprint.
        try:
            assert recovery._empty(reader, root) == original
        except AssertionError:
            failures.append(f"{point}.empty_state_changed")
        return session, tx.state.get("reserved"), len(tx.facts.get("release", {}))


def _startup(phase, wire, variant, failures, gaps):
    # #80 sends only the envelope into a fresh interpreter. Its return requires
    # matching PID, join and a successful exit, even for a rejected configuration.
    result, sequence, count = startup._generation(wire)
    for field, actual, expected in (("result", result, variant["sequence"][-1]),
                                    ("sequence", sequence, variant["sequence"]),
                                    ("initializations", count, variant["initializations"])):
        if type(actual) is not type(expected) or (field == "initializations" and count < 0):
            gaps.append(f"{phase}.{field}")
        elif actual != expected:
            failures.append(f"{phase}.{field}")
    q.emit(phase, variant=variant["name"], input_sha256=sha256(wire).hexdigest(),
           result=result, sequence=sequence, initializations=count, scope="child-thread")


@pytest.mark.parametrize("name", startup.NAMES, ids=startup.NAMES)
def test_s21_restart_account(db, ctx, tmp_path, name):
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
        reader = None
        try:
            reader, reserved, releases = _snapshot(database, original, root, sessions, point, failures)
            values.update(reserved=reserved, releases=releases)
        except Exception as error:
            gaps.append(f"{point}.read.{type(error).__name__}")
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
        q.emit(point, variant=name, reader=asdict(reader) if reader else "UNKNOWN",
               local=values, delta=delta or None, failures=failures, unknown=gaps)

    def require_local():
        if failures or gaps:
            pytest.fail(f"{'FAIL' if failures else 'UNKNOWN'}:S21 violations={failures} gaps={gaps}")

    for phase in ("start", "restart"):
        envelope, variant = startup._case(name)
        wire = q.wire(envelope)
        if phase == "start":
            first = wire
        else:
            assert wire == first
        check(phase + ".before")
        require_local()
        try:
            _startup(phase, wire, variant, failures, gaps)
        except Exception as error:
            # A missing child report cannot authorize restart. Still inspect the book.
            try:
                check(phase + ".after")
            except Exception as read_error:
                error.add_note(f"{phase}.after: {read_error!r}")
            error.add_note(f"S21 UNKNOWN={phase}.exit_or_report FAIL={failures} gaps={gaps}")
            raise
        check(phase + ".after")
        require_local()
    assert len(history) == 4 and len(sessions) == 5
