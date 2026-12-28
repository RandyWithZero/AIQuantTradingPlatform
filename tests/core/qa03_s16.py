"""Explicit QA-03 nodes. Combine the S16 and Core branches, one fresh lab per node."""

from dataclasses import replace
from uuid import uuid4

import pytest

from backend.oms import store
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_s15 import _start
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.core.qa03_unclaimed import BatchWindow, TABLES, _Sample
from tests.risk.conftest import ctx, vectors  # noqa: F401


def test_s16_unclaimed_original_batches(db, ctx, vectors, tmp_path):
    _, _, origin, ctx = _start(db, ctx, vectors, tmp_path / "gateway", "S16")
    window = BatchWindow(db, origin)
    assert window.observe(origin, "INITIAL", revision=0) == 0
    plan = q.commit_intent(db, origin.raw, ctx, origin.keys)
    assert window.observe(origin, "T1_PENDING", revision=1) == 0
    with store.locked(db, "RECEIVE") as tx:
        window.check_local(tx, origin)
        q.receive_work(tx, origin.raw, ctx, origin.keys, plan)
    assert window.observe(origin, "READY", revision=2) == 0
    with db.transaction():
        tx = store.committed(db)
        assert tx.revision == 2 and tx.state["status"] == "READY"
        assert tx.state["reserved"] == 10000 and tx.get("attempt") is None
        assert tx.get("consumed_by") is None and tx.get("release") is None
        q.verify_work(tx, ctx, origin.raw, plan)
    assert window.observe(origin, "READY_REREAD", revision=2) == 0


def test_s16_rejects_different_reservation(db, ctx, vectors, tmp_path):
    _, _, origin, ctx = _start(db, ctx, vectors, tmp_path / "gateway", "S16")
    window = BatchWindow(db, origin)
    q.issue(db, origin.raw, ctx, origin.keys)
    other = replace(origin, keys=replace(origin.keys, reservation_id=str(uuid4())))
    with pytest.raises(RuntimeError, match="BLOCKED:S16_LEDGER_EVIDENCE") as caught:
        window.observe(other, "WRONG_ORIGIN", revision=2)
    assert caught.value.__cause__.args == ("S16_LEDGER_ORIGIN",)
    assert caught.value.args[1].counts == {}


def test_s16_no_late_creation_to_infer_zero(db, ctx, vectors, tmp_path):
    _, _, origin, ctx = _start(db, ctx, vectors, tmp_path / "gateway", "S16")
    q.issue(db, origin.raw, ctx, origin.keys)
    with pytest.raises(RuntimeError, match="S16_LATE_SETUP"):
        BatchWindow(db, origin)
    assert db.execute("SELECT to_regclass('t4_batch')").fetchone() == (None,)


def test_s16_initial_zero_cannot_prove_ready(db, ctx, vectors, tmp_path):
    _, _, origin, _ = _start(db, ctx, vectors, tmp_path / "gateway", "S16")
    window = BatchWindow(db, origin)
    with pytest.raises(RuntimeError, match="BLOCKED:S16_LEDGER_EVIDENCE") as caught:
        window.observe(origin, "READY", revision=2)
    assert caught.value.__cause__.args == ("S16_LEDGER_REVISION",)
    assert caught.value.args[1].counts["t4_batch"] == 0


@pytest.mark.parametrize("values,gap,expected", [
    ((0, 0, 0, 0, 0), None, "EMPTY"),
    ((), "scan:UndefinedTable", "BLOCKED"),
    ((False, 0, 0, 0, 0), None, "BLOCKED"),
    ((0, 0, 0, 0, 0), "connection_exit:ConnectionError", "BLOCKED"),
    ((1,), "scan:UndefinedTable", "FAIL"),
    ((1, 1, 1, 1, 1), "transaction_exit:ConnectionError", "FAIL"),
], ids=["empty", "absent", "wrong-type", "lost-exit", "batch-then-gap", "batch-then-exit"])
def test_s16_batch_grading(values, gap, expected):
    # Classification only. These values never enter a ledger or a live observation.
    assert _Sample("classification", dict(zip(TABLES, values)), gap=gap).result() == expected
