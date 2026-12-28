"""Explicit Core nodes on the S26 joint tree. One new isolated lab per DB case."""

from dataclasses import replace

import pytest

from tests.acceptance.simulator import qa03_s06 as workers
from tests.acceptance.simulator import qa03_s15 as prior
from tests.acceptance.simulator import qa03_s26 as local
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.core.qa03_refusal import RefusalWindow, _read_audit
from tests.core.qa03_unclaimed import TABLES, _Sample
from tests.oms.conftest import connect
from tests.risk.conftest import ctx, vectors  # noqa: F401


def _case(db, ctx, vectors, tmp_path, index):
    _, case, original, parent = prior._start(db, ctx, vectors, tmp_path / "gateway", "S26")
    raw, actor = local._stimulus(original.raw, parent, case["variants"][index])
    return original, replace(original, raw=raw), index, parent, actor


@pytest.mark.parametrize("index,reason", [
    (0, "VERSION_UNSUPPORTED"), (1, "CURRENCY_MISMATCH"), (2, "SCHEMA_INVALID"),
    (3, "UNIT_INVALID"), (4, "SCHEMA_INVALID"), (5, "FORBIDDEN"), (6, "FORBIDDEN"),
], ids=["version", "currency", "precision", "unit", "research", "readonly-submit", "readonly-policy"])
def test_s26_batches(db, ctx, vectors, tmp_path, index, reason):
    args = _case(db, ctx, vectors, tmp_path, index)
    _, origin, _, _, actor = args
    window = RefusalWindow(db, *args)
    assert window.observe(origin, "INITIAL", revision=0) == 0
    locked = []

    def capture(tx):
        assert tx.db is db
        locked.append((workers._session(db), workers._xid(db)))

    result, xid = window.attempt(origin, actor, locked_check=capture)
    assert result == reason
    assert (xid is None) == (index == 6)
    assert locked == ([] if index == 6 else [(window._writer_session, xid)])
    assert window.observe(origin, "AFTER_ATTEMPT", revision=int(index != 6)) == 0
    assert len(window._sessions) == 3
    if index == 6:
        assert window._audit is None
    else:
        assert window._audit[:4] == (prior._owner(xid), 1, "T1", reason)


@pytest.mark.parametrize("index", [0, 5], ids=["substitute-I", "wrong-actor"])
def test_s26_before_setup(db, ctx, vectors, tmp_path, index):
    original, origin, _, parent, actor = _case(db, ctx, vectors, tmp_path, index)
    with pytest.raises(RuntimeError, match="S26_ACTOR" if index else "S26_INPUT"):
        if index:
            RefusalWindow(db, original, origin, index, parent, parent)
        else:
            RefusalWindow(db, original, original, index, parent, actor)
    assert db.execute("SELECT to_regclass('t4_batch')").fetchone() == (None,)


def test_s26_same_reason_wrong_bytes(db, ctx, vectors, tmp_path):
    args = _case(db, ctx, vectors, tmp_path, 2)
    original, _, _, parent, _ = args
    window = RefusalWindow(db, *args)
    # Precision and research both yield SCHEMA_INVALID. Their L cuts cannot be exchanged.
    raw, _ = local._stimulus(original.raw, parent, local.CASES[4][0])
    with pytest.raises(RuntimeError, match="BLOCKED:S26_LEDGER_EVIDENCE") as caught:
        window.observe(replace(original, raw=raw), "INITIAL", revision=0)
    assert caught.value.__cause__.args == ("S16_LEDGER_ORIGIN",)
    assert caught.value.args[1].counts == {}


@pytest.mark.parametrize("index", [0, 6], ids=["missing-T1", "missing-ACL"])
def test_s26_no_attempt(db, ctx, vectors, tmp_path, index):
    args = _case(db, ctx, vectors, tmp_path, index)
    origin = args[1]
    window = RefusalWindow(db, *args)
    assert window.observe(origin, "INITIAL", revision=0) == 0
    with pytest.raises(RuntimeError, match="BLOCKED:S26_LEDGER_EVIDENCE") as caught:
        window.observe(origin, "AFTER_ATTEMPT", revision=int(index != 6))
    assert caught.value.__cause__.args == ("S26_NO_REFUSAL",)
    assert caught.value.args[1].counts == dict.fromkeys(TABLES, 0)


def test_s26_audit_ownership(db, ctx, vectors, tmp_path):
    args = _case(db, ctx, vectors, tmp_path, 5)
    _, origin, _, _, actor = args
    window = RefusalWindow(db, *args)
    assert window.observe(origin, "INITIAL", revision=0) == 0
    result, xid = window.attempt(origin, actor)
    # Compare to a real different committed transaction. Never rewrite the audit.
    with connect(origin.schema) as reader, reader.transaction():
        reader.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        with pytest.raises(RuntimeError, match="S26_REFUSAL_AUDIT"):
            _read_audit(reader, origin, window._setup, result)
        with pytest.raises(RuntimeError, match="S26_REFUSAL_AUDIT"):
            _read_audit(reader, origin, xid, "SCHEMA_INVALID")
        with pytest.raises(ValueError, match="S05_MISSING_H1_XID"):
            _read_audit(reader, origin, None, result)
    with pytest.raises(RuntimeError, match="BLOCKED:S26_LEDGER_EVIDENCE") as caught:
        window.observe(origin, "AFTER_ATTEMPT", revision=0)
    assert caught.value.__cause__.args == ("S26_EXPECTED_REVISION",)


@pytest.mark.parametrize("counts,gap,grade", [
    ({}, "missing relation", "BLOCKED"),
    (dict.fromkeys(TABLES, 0), "missing audit", "BLOCKED"),
    ({"t4_batch": 1}, "lost next table", "FAIL"),
    (dict.fromkeys(TABLES, 0) | {"t4_batch": 2}, "lost audit", "FAIL"),
    ({"t4_batch": 0, "t4_inbox": 1}, "lost exit", "FAIL"),
], ids=["absent", "no-audit", "batch-gap", "batch-audit", "inbox-exit"])
def test_s26_lost_evidence(counts, gap, grade):
    # Pure grading samples, never supplied to a reader or reported as measurements.
    assert _Sample("AFTER_ATTEMPT", counts, gap=gap).result() == grade
