"""Explicit source selectors on the S26 joint tree. One fresh isolated lab per node."""

from dataclasses import replace
from hashlib import sha256

import pytest

from backend.risk.model import Keys, Plan, Verdict
from backend.simulator import ready, s26
from backend.simulator.evidence import Config
from backend.simulator.gateway import Gateway
from backend.simulator.source import _transaction, read_committed
from tests.acceptance.simulator import qa03_s05 as recovery
from tests.acceptance.simulator import qa03_s15 as prior
from tests.acceptance.simulator import qa03_s26 as local
from tests.acceptance.simulator import qa03_s26_csl as csl
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.risk.conftest import ctx, vectors  # noqa: F401
from tests.simulator.qa03_unclaimed import _reference
from tests.simulator.test_source import original  # noqa: F401


def _case(db, ctx, vectors, root, index):
    fixture, case, baseline, ctx = prior._start(db, ctx, vectors, root, "S26")
    assert case["variants"] == [change for change, _ in local.CASES]
    variant = case["variants"][index]
    raw, actor = local._stimulus(baseline.raw, ctx, variant)
    origin = replace(baseline, raw=raw)
    binding = csl._binding(baseline, origin, index, variant, actor)
    config = Config(**fixture["configuration"], instrument_id="SYNTH",
                    venue="LOCAL_SIM", currency="USD", tick_cents=1)
    return baseline, actor, config, dict(binding=binding, **_reference(origin))


def _enroll(root, config, args):
    return s26.enroll(root, config, q.SESSIONS.get, "venue", **args)


def _read(pin, config, args):
    return s26.read_ready(pin, config, q.SESSIONS.get, "oms", **args)


def _initial(pin, config, args):
    cut = _read(pin, config, args)
    assert type(pin) is s26.Observation and pin.intent == args["raw"]
    assert cut.verdict == "OK" and cut.writer is False and (cut.calls, cut.submissions) == (0, 0)
    assert cut.entries.revision == cut.source.revision == 0 and cut.entries.tip != cut.source.tip
    for directory in (pin.root / "entries", pin.root):
        with _transaction(directory, "ro") as reader:
            assert reader.execute("SELECT run,raw FROM observation").fetchall() == [(pin.run, args["raw"])]
    return cut


@pytest.mark.parametrize("index", range(7), ids=[
    "version", "currency", "precision", "unit", "research", "readonly-submit", "readonly-policy",
])
def test_s26_actual_input(db, ctx, vectors, tmp_path, index):
    root = tmp_path / "gateway"
    baseline, actor, config, args = _case(db, ctx, vectors, root, index)
    raw, reason = args["raw"], local.CASES[index][1]
    if index < 5:
        assert raw != baseline.raw
        with pytest.raises(ValueError, match=f"^{reason}$"):
            ready.enroll(root, config, q.SESSIONS.get, "venue", **_reference(replace(baseline, raw=raw)))
        assert not root.exists()
    pin = _enroll(root, config, args)
    opening = _initial(pin, config, args)
    # Only the actual operation below can establish a business refusal.
    try:
        if index == 6:
            assert local._policy(raw, actor) == (reason, None)
        else:
            assert q.issue(db, raw, actor, baseline.keys) == Plan(Verdict((reason,)))
    except Exception as first:
        try:
            closing = _read(pin, config, args)
            first.add_note(f"S26_SOURCE {closing!r}")
        except Exception as later:
            first.add_note(f"S26_SOURCE UNKNOWN {type(later).__name__}")
        raise
    closing = _read(pin, config, args)
    assert closing is not opening and closing == opening


def test_s26_bound_input(db, ctx, vectors, tmp_path):
    root = tmp_path / "gateway"
    baseline, _, config, args = _case(db, ctx, vectors, root, 4)
    changed = dict(args, raw=baseline.raw,
                   binding=dict(args["binding"], input_sha256=sha256(baseline.raw).hexdigest()))
    with pytest.raises(ValueError, match="^S26_INPUT$"):
        _enroll(root, config, changed)
    with pytest.raises(ValueError, match="^CONFIG_UNSAFE$"):
        _enroll(root, replace(config, allow_options=True), args)
    assert not root.exists()
    pin = _enroll(root, config, args)
    for mismatch in (changed, dict(args, raw=args["raw"] + b" "),
                     dict(args, database=("other", *args["database"][1:])),
                     dict(args, keys=args["keys"][::-1]),
                     dict(args, binding=dict(args["binding"], scope=("SIMULATOR", "B")))):
        with pytest.raises(ValueError, match="^S26_REFERENCE$"):
            _read(pin, config, mismatch)
    with pytest.raises(PermissionError):
        s26.read_ready(pin, config, q.SESSIONS.get, "venue", **args)
    with pytest.raises(FileExistsError):
        _enroll(root, config, args)
    _initial(pin, config, args)


def test_s26_same_bytes_different_operation(db, ctx, vectors, tmp_path):
    root = tmp_path / "gateway"
    baseline, actor, config, args = _case(db, ctx, vectors, root, 5)
    pin = _enroll(root, config, args)
    variant = local.CASES[6][0]
    raw, policy = local._stimulus(baseline.raw, actor, variant)
    assert raw == pin.intent
    other = csl._binding(baseline, baseline, 6, variant, policy)
    with pytest.raises(ValueError, match="^S26_REFERENCE$"):
        _read(pin, config, dict(args, binding=other))
    # A mutated copy of the caller's dict must not change the retained pin.
    args["binding"]["session"]["operation"] = "mutate_policy"
    with pytest.raises(ValueError, match="^S26_REFERENCE$"):
        _read(pin, config, args)


@pytest.mark.parametrize("lane", ["C", "S"])
@pytest.mark.parametrize("fault", ["missing", "wrong-raw", "other-run"])
def test_s26_unproved_lane(db, ctx, vectors, tmp_path, lane, fault):
    root = tmp_path / "gateway"
    baseline, _, config, args = _case(db, ctx, vectors, root, 1)
    pin = _enroll(root, config, args)
    _initial(pin, config, args)
    directory = root / "entries" if lane == "C" else root
    path = directory / "source.db"
    if fault == "wrong-raw":
        with _transaction(directory, "rw") as writer:
            assert writer.execute("UPDATE observation SET raw=?", (baseline.raw,)).rowcount == 1
    else:
        path.rename(path.with_suffix(".held"))
        if fault == "other-run":
            other = _enroll(tmp_path / "other", config, args)
            assert other.run != pin.run
            (other.root / path.relative_to(root)).rename(path)
    cut = _read(pin, config, args)
    assert cut.verdict == "BLOCKED" and path.exists() == (fault != "missing")
    assert (cut.calls, cut.submissions) == ((None, 0) if lane == "C" else (0, None))
    assert (cut.entries is None, cut.source is None) == (lane == "C", lane == "S")


@pytest.mark.parametrize("lost", ["C", "S"])
def test_s26_positive_survives_loss(db, ctx, tmp_path, original, lost):
    # Separate adverse control only. Use #87's independently valid T2 fixture,
    # never convert an invalid event or issue anything for a refusal case.
    root = tmp_path / "gateway"
    source, config = original["origin"], original["config"]
    ticket = source.attempt
    keys = Keys(ticket.grant.decision_event, ticket.decision_id,
                ticket.grant.authorization_id, ticket.reservation_id)
    database = recovery._database(db)
    baseline = recovery.Origin(database[3], database, recovery._empty(db, root), source.intent, keys)
    variant = local.CASES[5][0]
    raw, actor = local._stimulus(baseline.raw, ctx, variant)
    args = dict(binding=csl._binding(baseline, baseline, 5, variant, actor), **_reference(baseline))
    pin = _enroll(root, config, args)
    assert raw == source.intent
    with pytest.raises(ValueError, match="^READY_REFERENCE$"):
        ready._ReadyWriter(pin, source)
    with pytest.raises(TypeError):
        Gateway(**original, source_dir=pin)
    _initial(pin, config, args)

    # Only a real, separately validated #87 writer may own the same stream.
    writer = ready.Registration(root, pin.run, database, source.intent, args["keys"])
    gateway = Gateway(**original, source_dir=writer)
    if lost == "S":
        with pytest.raises(PermissionError, match="^FORBIDDEN$"):
            gateway.submit("oms", ticket)
    else:
        result = gateway.submit(ticket.owner, ticket)
    current = _read(pin, config, args)
    assert current.verdict == "FAIL" and current.writer is True
    assert (current.calls, current.submissions) == ((1, 1) if lost == "C" else (1, 0))
    if lost == "C":
        committed = read_committed(root, config, source, q.SESSIONS.get, "oms", ticket.ref,
                                   retained=(current.source,))
        assert committed.outcome == result and result.state == "ACCEPTED"
    path = (root / "entries" if lost == "C" else root) / "checkpoint.db"
    path.rename(path.with_suffix(".held"))
    after = _read(pin, config, args)
    assert not path.exists() and after.verdict == "FAIL"
    assert (after.calls, after.submissions) == ((None, 1) if lost == "C" else (1, None))
