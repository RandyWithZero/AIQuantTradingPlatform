"""S04. A valid same-key change must leave the accepted order intact."""

import json

import pytest

from backend.core.contracts import SCOPE, decode, digest
from backend.data import outbox
from backend.oms import store
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_entry import fill_once, initial, propose_locked
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.risk.conftest import ctx, vectors  # noqa: F401


def quantity_eleven(raw):
    original = decode(raw, "OrderIntent")
    order = original["payload"]
    assert order["qty"] == "10"
    changed = dict(order, qty="11")
    changed.pop("intent_hash")
    changed["intent_hash"] = digest(dict(environment=original["environment"],
                                         account_id=original["account_id"], payload=changed))
    assert changed["intent_hash"] != order["intent_hash"]
    variant = q.wire(dict(original, payload=changed))
    checked = outbox.canonical_intent(decode(variant, "OrderIntent"))
    assert checked == dict(order, qty="11", intent_hash=changed["intent_hash"])
    return variant


def rows(db):
    return tuple(db.execute(sql).fetchall() for sql in (
        "SELECT xmin::text,* FROM data01.intake",
        "SELECT xmin::text,* FROM data01.event_key ORDER BY event_id",
        "SELECT xmin::text,* FROM data01.delivery",
        "SELECT xmin::text,* FROM oms_control",
        "SELECT xmin::text,* FROM oms_fact ORDER BY kind,identity",
        "SELECT xmin::text,* FROM oms_audit ORDER BY seq",
    ))


def test_s04_same_key_quantity_conflict(db, ctx, vectors, tmp_path):
    qa, raw, ctx, keys = initial(db, ctx, vectors, "S04", ["submit", "replay_same_key_quantity_11", "E1"])
    plan = q.issue(db, raw, ctx, keys)

    def conflict(conn, original):
        variant = quantity_eleven(raw)
        before = rows(conn)
        with conn.transaction():
            assert conn.execute("SELECT environment,account_id FROM oms_control FOR UPDATE").fetchall() == [SCOPE]
            tx = store.committed(conn)
            q.verify_work(tx, ctx, raw, plan)
            assert tx.state == original.state and tx.state["status"] == "OPEN"
            assert tx.facts == original.facts and tx.get("mapping")["ref"] == plan.reservation.intent_id
            result, seen, backend, xid = propose_locked(tx, variant, ctx, keys)
            assert seen is not None
            assert conn.execute("SELECT xmin::text FROM oms_audit WHERE action='T1'").fetchall() == [(seen,)]
            assert result.verdict.reasons == ("INTENT_CONFLICT",) and result.replay_id is None
            with pytest.raises(ValueError, match="^INTENT_CONFLICT$"):
                outbox.replay(conn, SCOPE, json.loads(variant))
            assert rows(conn) == before
        assert rows(conn) == before
        q.emit("conflict", backend=backend, xid=xid, original_xmin=seen, result=result.verdict.primary,
               original=raw.decode(), variant=variant.decode(), mapping=tx.get("mapping"), reserve=tx.get("reserve"))

    fill_once(db, tmp_path / "s04", qa, raw, ctx, plan, conflict=conflict)
