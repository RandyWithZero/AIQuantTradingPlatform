"""S26 independent cuts. Run separately from #99, in a fresh exclusive lab."""

import json
from dataclasses import asdict, replace
from hashlib import sha256

import pytest

from backend.core.contracts import SCOPE
from backend.risk.model import Plan, Verdict
from backend.simulator import ready
from backend.simulator.evidence import Config
from tests.acceptance.simulator import qa03_s05 as recovery
from tests.acceptance.simulator import qa03_s15 as prior
from tests.acceptance.simulator import qa03_s26 as local
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.core.qa03_unclaimed import BatchWindow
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
        self.failures, self.gaps = [], []

    def count(self, key, value):
        if type(value) is int and value >= 0:
            self.counts[key] = value
            if value:
                self.failures.append(key)

    def read_source(self, pin, config, origin, root, directories, previous=None):
        if (pin.root != root.absolute() or pin.intent != origin.raw or pin.database != origin.database
                or pin.keys != _reference(origin)["keys"] or not pin.run
                or (previous is not None and previous.run != pin.run)):
            raise RuntimeError("S26_SOURCE_REFERENCE")
        self.run = pin.run
        current = ready.read_ready(pin, config, q.SESSIONS.get, "oms", **_reference(origin))
        self.source = current
        self.count("C", current.calls)
        self.count("S", current.submissions)
        if current.writer is True:
            self.failures.append("writer")
        if type(current.writer) is not bool or current.entries is None or current.source is None:
            self.gaps.append("source checkpoint")
        if previous is not None and previous.source != current:
            self.gaps.append("source changed")
        if ((_directory(root.parent), _directory(root)) != directories
                or list(root.parent.iterdir()) != [root]):
            self.gaps.append("directory changed")

    def read_batches(self, window, origin, revision):
        try:
            self.count("L", window.observe(origin, self.stage, revision=revision))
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
                      source=asdict(self.source) if self.source is not None else None,
                      violations=self.failures, missing=self.gaps, o5=["UNKNOWN", "UNKNOWN"])
        try:
            q.emit("S26_CSL", **report)
        except Exception as error:
            self.gaps.append("output")
            errors.append(("output", error))
        first = errors[0][1] if errors else None
        if self.failures:
            raise AssertionError("FAIL:S26_CSL", report) from first
        if self.gaps:
            raise RuntimeError("BLOCKED:S26_CSL", report) from first


@pytest.mark.parametrize("index", range(7), ids=[
    "version", "currency", "precision", "unit", "research", "readonly-submit", "readonly-policy",
])
def test_s26_csl(db, ctx, vectors, tmp_path, index):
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
        # #87 validates the actual bytes before creating either lane. Never
        # retry a rejected enrollment with the valid pre-mutation projection.
        phase = "ready.enroll"
        pin = ready.enroll(root, config, q.SESSIONS.get, "venue", **_reference(origin))
        phase = "ready.read_ready"
        directories = parent, _directory(root)
        opening.read_source(pin, config, origin, root, directories)
        if not opening.gaps and not opening.failures and None not in (opening.counts["C"], opening.counts["S"]):
            phase = "BatchWindow"
            window = BatchWindow(db, origin)
            phase = "BatchWindow.observe"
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
        if acl:
            result, xid = local._policy(raw, actor)
            assert result == reason and xid is None
        else:
            plan = q.issue(db, raw, actor, origin.keys)
            assert plan == Plan(Verdict((reason,)))
        assert local._authority(actor, fixture["policy"]) == authority
    except Exception as error:
        errors.append(("local", error))
        if isinstance(error, AssertionError):
            closing.failures.append("local")

    # Attempt both independent reads even on a local error or a lost lane.
    try:
        closing.read_source(pin, config, origin, root, directories, opening)
    except Exception as error:
        errors.append(("ready.read_ready", error))
    try:
        # Revision 1 is a rejected T1 with no originals. Do not relabel it
        # revision 0 or certify an empty scan if #86 cannot bind that state.
        closing.read_batches(window, origin, 0 if acl else 1)
    except Exception as error:
        errors.append(("BatchWindow.observe", error))
    closing.finish(errors)
