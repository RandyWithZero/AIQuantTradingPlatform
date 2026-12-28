"""S26 independent cuts. Run separately from #99, in a fresh exclusive lab."""

import json
import shutil
from dataclasses import asdict, replace
from hashlib import sha256

import pytest

from backend.core.contracts import SCOPE, digest
from backend.simulator import ready, s26
from backend.simulator.evidence import Config
from tests.acceptance.simulator import qa03_s05 as recovery
from tests.acceptance.simulator import qa03_s15 as prior
from tests.acceptance.simulator import qa03_s26 as local
from tests.acceptance.simulator import qa03_s26_t1 as t1
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.core.qa03_refusal import RefusalWindow
from tests.risk.conftest import ctx, vectors  # noqa: F401
from tests.simulator.qa03_unclaimed import _directory, _reference


def _binding(original, origin, index, variant, actor):
    session = actor.session
    boundary = session.boundary
    if ((boundary.environment, boundary.account_id) != actor.portfolio.scope
            or actor.portfolio.scope != origin.control[1:3] or actor.portfolio.scope != SCOPE
            or actor.mandate.scope != SCOPE or origin != replace(original, raw=origin.raw)):
        raise RuntimeError("BLOCKED:S26_ACCOUNT")
    if "role" in variant:
        operation = "T1" if variant["attempt"] == "submit" else "mutate_policy"
        if origin.raw != original.raw or (session.principal, session.role, session.operation) != (
                "viewer1", "VIEWER", operation):
            raise RuntimeError("BLOCKED:S26_VIEWER")
    else:
        # Check the single actual change against v2 before passing any bytes to #87.
        expected = json.loads(original.raw)
        field, = variant
        target = expected if field == "schema_version" else expected["payload"]
        target[{"quantity": "qty", "unit": "qty_unit"}.get(field, field)] = variant[field]
        if (origin.raw == original.raw or origin.raw != q.wire(expected)
                or (session.role, session.operation) != ("RISK", "T1")):
            raise RuntimeError("BLOCKED:S26_VARIANT")
    return dict(database=origin.database, scope=SCOPE, keys=asdict(origin.keys),
                variant=index + 1, change=variant.copy(), session=asdict(session),
                input_sha256=sha256(origin.raw).hexdigest())


class Cut:
    """Only accept zeros on complete reads. Retain positives before any later check."""

    def __init__(self, stage, binding):
        self.stage, self.binding = stage, binding
        self.counts = dict(C=None, S=None, L=None)
        self.source = self.run = None
        self.retained, self.verified = [], None
        self.failures, self.gaps = [], []

    def count(self, key, value):
        if type(value) is int and value >= 0:
            self.counts[key] = value
            if value:
                self.failures.append(key)

    def read_source(self, pin, config, origin, root, directories, previous=None):
        if (pin.root != root.absolute() or pin.intent != origin.raw or pin.database != origin.database
                or pin.keys != _reference(origin)["keys"] or not pin.run or pin.context != digest(self.binding)
                or (previous is not None and previous.run != pin.run)):
            raise RuntimeError("S26_SOURCE_REFERENCE")
        self.run = pin.run
        current = s26.read_ready(pin, config, q.SESSIONS.get, "oms",
                                 binding=self.binding, **_reference(origin))
        self._publish_source(current, root, directories, previous)

    def _publish_source(self, current, root, directories, previous):
        # A verified frame can establish a violation even if directory identity
        # is lost next. Withhold zeros in both representations until verified.
        for key, value in (("C", current.calls), ("S", current.submissions)):
            if type(value) is int and value > 0:
                self.count(key, value)
        self.source = replace(current, calls=self.counts["C"], submissions=self.counts["S"])
        if current.writer is True:
            self.failures.append("writer")
        if type(current.writer) is not bool or current.entries is None or current.source is None:
            self.gaps.append("source checkpoint")
        if previous is not None and previous.source != current:
            self.gaps.append("source changed")
        if ((_directory(root.parent), _directory(root)) != directories
                or list(root.parent.iterdir()) != [root]):
            self.gaps.append("directory changed")
            return
        if current.entries is not None and current.calls == 0:
            self.count("C", current.calls)
        if current.source is not None and current.submissions == 0:
            self.count("S", current.submissions)
        self.source = replace(current, calls=self.counts["C"], submissions=self.counts["S"])

    def read_batches(self, window, origin, revision):
        try:
            value = window.observe(origin, self.stage, revision=revision)
            # A missing caller handoff cannot be repaired from the reader's
            # private copy. Still retain adverse facts from its original scan.
            if self.stage == "INITIAL" or self.verified is not None or value:
                self.count("L", value)
        except AssertionError as error:
            if len(error.args) == 2 and error.args[0] == "S16_UNEXPECTED_LEDGER_ROWS":
                sample = error.args[1]
                self.failures.append("T4 rows")
                if sample.counts.get("t4_batch", 0) > 0:
                    self.count("L", sample.counts["t4_batch"])
                if sample.gap:
                    self.gaps.append(sample.gap)
            raise

    def finish(self, errors):
        self.gaps.extend(k for k, v in self.counts.items() if v is None)
        self.gaps.extend(f"{where}: {error!r}" for where, error in errors)
        report = dict(stage=self.stage, binding=self.binding, run=self.run, counts=self.counts,
                      locked=[asdict(item) for item in self.retained], verified=self.verified,
                      source=asdict(self.source) if self.source is not None else None,
                      violations=self.failures, missing=self.gaps, o5=["UNKNOWN", "UNKNOWN"])
        try:
            q.emit("S26_CSL", **report)
        except Exception as error:
            self.gaps.append("output")
            errors.append(("output", error))
        self.require(report, errors[0][1] if errors else None)

    def require(self, report, first):
        if self.failures:
            raise AssertionError("FAIL:S26_CSL", report) from first
        if self.gaps:
            raise RuntimeError("BLOCKED:S26_CSL", report) from first


def _exercise(db, ctx, vectors, tmp_path, index, fault=None, *, window_type=RefusalWindow):
    root = tmp_path / "only-source" / "gateway"
    root.parent.mkdir()
    fixture, case, original, ctx = prior._start(db, ctx, vectors, root, "S26")
    assert case["variants"] == [change for change, _ in local.CASES]
    oracle = fixture["oracles"][case["oracle"]]
    assert [oracle[k] for k in ("calls", "submissions", "ledger_business_events")] == [0, 0, 0]
    variant, reason = case["variants"][index], local.CASES[index][1]
    raw, actor = local._stimulus(original.raw, ctx, variant)
    origin = replace(original, raw=raw)
    binding = _binding(original, origin, index, variant, actor)
    authority = local._authority(actor, fixture["policy"])
    config = Config(**fixture["configuration"], instrument_id="SYNTH", venue="LOCAL_SIM",
                    currency="USD", tick_cents=1)
    opening = Cut("INITIAL", binding)
    phase, errors = "directory", []
    try:
        parent = _directory(root.parent)
        # Observation only. No T2, gateway or fallback to the valid projection.
        phase = "s26.enroll"
        pin = s26.enroll(root, config, q.SESSIONS.get, "venue",
                         binding=binding, **_reference(origin))
        phase = "s26.read_ready"
        directories = parent, _directory(root)
        opening.read_source(pin, config, origin, root, directories)
        if not opening.gaps and not opening.failures and None not in (opening.counts["C"], opening.counts["S"]):
            phase = "RefusalWindow"
            window = window_type(db, original, origin, index, ctx, actor)
            phase = "RefusalWindow.observe"
            opening.read_batches(window, origin, 0)
    except Exception as error:
        errors.append((phase, error))
    opening.finish(errors)

    closing = Cut("AFTER_ATTEMPT", binding)
    acl = variant.get("attempt") == "mutate_policy"
    errors = []
    try:
        if (_binding(original, origin, index, variant, actor) != binding
                or recovery._database(db) != origin.database or raw != origin.raw):
            raise RuntimeError("BLOCKED:S26_CALL_BINDING")
        result, unit = t1.attempt(window, db, origin, actor, reason, binding, opening.run, closing.retained)
        assert local._authority(actor, fixture["policy"]) == authority
    except Exception as error:
        errors.append(("local", error))
        if isinstance(error, AssertionError):
            closing.failures.append("local")

    # Handoff controls never change the retained lock sample.
    if not errors:
        try:
            if _binding(original, origin, index, variant, actor) != binding or pin.run != opening.run:
                raise RuntimeError("BLOCKED:S26_CALL_BINDING")
            if fault is not None:
                assert unit is not None and closing.retained == [unit]
            if fault == "missing":
                unit = replace(unit, xid=None)
            elif fault == "epoch":
                unit = replace(unit, xid=str(int(unit.xid) ^ (1 << 32)))
            elif fault == "session":
                unit = replace(unit, writer=replace(unit.writer, pid=unit.writer.pid + 1))
            closing.verified = t1.verify(db, origin, actor, result, binding, opening.run,
                                         closing.retained, unit)
        except Exception as error:
            errors.append(("handoff", error))
            if isinstance(error, AssertionError):
                closing.failures.append("unexpected write")

    if fault == "replacement":
        # Closed logs, identical registration and run, different root inode.
        held = root.rename(tmp_path / "retained")
        shutil.copytree(held, root)
        assert _directory(root.parent) == parent and _directory(root) != directories[1]
        assert list(root.parent.iterdir()) == [root]

    # Attempt both independent reads even on a local error or a lost lane.
    try:
        closing.read_source(pin, config, origin, root, directories, opening)
    except Exception as error:
        errors.append(("s26.read_ready", error))
    try:
        closing.read_batches(window, origin, 0 if acl else 1)
    except Exception as error:
        errors.append(("RefusalWindow.observe", error))
    closing.finish(errors)


@pytest.mark.parametrize("index", range(7), ids=[
    "version", "currency", "precision", "unit", "research", "readonly-submit", "readonly-policy",
])
def test_s26_csl(db, ctx, vectors, tmp_path, index):
    _exercise(db, ctx, vectors, tmp_path, index)


@pytest.mark.parametrize("fault", ["missing", "epoch", "session"])
def test_s26_t1_handoff(db, ctx, vectors, tmp_path, fault):
    calls, returned = [], []

    class TracedWindow(RefusalWindow):
        def observe(self, origin, stage, *, revision):
            calls.append((stage, revision))
            value = super().observe(origin, stage, revision=revision)
            returned.append((stage, value))
            return value

    with pytest.raises(RuntimeError) as stopped:
        _exercise(db, ctx, vectors, tmp_path, 5, fault, window_type=TracedWindow)
    code, report = stopped.value.args
    assert code == "BLOCKED:S26_CSL" and report["stage"] == "AFTER_ATTEMPT"
    reason = "MISSING_XID" if fault == "missing" else "T1_MISBOUND"
    assert stopped.value.__cause__.args == ("BLOCKED:S26_" + reason,)
    assert len(report["locked"]) == 1 and report["verified"] is None
    assert calls == [("INITIAL", 0), ("AFTER_ATTEMPT", 1)]
    assert returned == [("INITIAL", 0), ("AFTER_ATTEMPT", 0)]
    assert all(type(value) is int for _, value in returned)
    assert report["counts"] == dict(C=0, S=0, L=None)
    assert len(report["missing"]) == 2 and "L" in report["missing"]


def test_s26_replaced_directory(db, ctx, vectors, tmp_path):
    with pytest.raises(RuntimeError) as stopped:
        _exercise(db, ctx, vectors, tmp_path, 5, "replacement")
    code, report = stopped.value.args
    assert code == "BLOCKED:S26_CSL" and report["stage"] == "AFTER_ATTEMPT"
    assert report["missing"] == ["directory changed", "C", "S"]
    assert report["counts"] == dict(C=None, S=None, L=0)
    source = report["source"]
    assert source["calls"] is source["submissions"] is None
    assert source["entries"]["revision"] == source["source"]["revision"] == 0


@pytest.mark.parametrize("column", ["empty", "C", "S"])
def test_s26_directory_error(tmp_path, column):
    # Classification only. Lose the directory after a frame read, before
    # publication. Do not emit these values as source observations.
    root = tmp_path / "gateway"
    root.mkdir()
    directories = _directory(root.parent), _directory(root)
    root.rename(tmp_path / "retained")
    cut = Cut("CLASSIFICATION_ONLY", {})
    calls, submissions = int(column == "C"), int(column == "S")
    current = ready.Cut(calls, submissions, column != "empty",
                        ready.Checkpoint(calls, "classification-C"),
                        ready.Checkpoint(submissions, "classification-S"))
    with pytest.raises(FileNotFoundError) as lost:
        cut._publish_source(current, root, directories, None)
    cut.gaps.append(str(lost.value))
    with pytest.raises(RuntimeError if column == "empty" else AssertionError) as stopped:
        cut.require({}, lost.value)
    assert stopped.value.__cause__ is lost.value
    assert stopped.value.args[0] == ("BLOCKED:S26_CSL" if column == "empty" else "FAIL:S26_CSL")
    assert cut.failures == ([] if column == "empty" else [column, "writer"])
    expected = (1 if column == "C" else None, 1 if column == "S" else None)
    assert (cut.counts["C"], cut.counts["S"]) == (cut.source.calls, cut.source.submissions) == expected


@pytest.mark.parametrize("column", ["C", "S", "L"])
def test_s26_positive_before_gap(column):
    # Classification only. Never publish these inputs as an observed cut.
    cut = Cut("CLASSIFICATION_ONLY", {})
    cut.count(column, 1)
    error = RuntimeError("BLOCKED:S26_MISSING_XID")
    cut.gaps.append(str(error))
    with pytest.raises(AssertionError) as stopped:
        cut.require({}, error)
    assert stopped.value.args[0] == "FAIL:S26_CSL" and stopped.value.__cause__ is error
    assert cut.counts[column] == 1 and cut.failures == [column]
