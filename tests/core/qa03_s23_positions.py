"""Explicit S23 account controls. One approved disposable database per selector."""

import json
from contextlib import contextmanager
from dataclasses import replace
from hashlib import sha256

import pytest
from psycopg.types.json import Jsonb

from backend.core import t4
from backend.core.s23 import contract
from tests.acceptance.simulator import qa03_s05 as recovery
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.core.qa03_s23 import PositionRead, StockRead
from tests.oms.conftest import connect
from tests.risk.conftest import ctx, option, vectors  # noqa: F401


def test_s23_contract_key(option):
    data = q.INPUT.read_bytes()
    assert sha256(data).hexdigest() == q.CHECKSUM
    original = json.loads(data)["disabled_option"]
    delivery = original["deliverable"]
    # Only the terms identify the contract. Neither size nor quoted price is a balance.
    assert contract() == {k: v for k, v in option.items() if k not in ("qty", "premium")}
    assert contract() == dict(
        security_type="OPTION", instrument_id=original["instrument"], underlying=original["underlying"],
        right=original["right"], strike=original["strike"], expiry=original["expiry"],
        currency=original["currency"], multiplier=original["multiplier"], qty_unit="CONTRACT",
        deliverable=dict(instrument_id=delivery["instrument"], qty=delivery["quantity"], qty_unit="SHARE"))


def _open(db, ctx, contracts):
    database = recovery._database(db)
    with db.transaction():
        db.execute(t4._DDL)
        batch, = db.execute("SELECT oid,relfilenode FROM pg_class WHERE oid='t4_batch'::regclass").fetchall()
        stock = StockRead.bind(ctx, database, batch)
        positions = PositionRead.open(db, ctx, stock, contracts=contracts)
    return positions


@contextmanager
def _reader(positions):
    with connect(positions.stock.database[3]) as reader, reader.transaction():
        reader.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        tx = t4._account(reader, readonly=True)
        assert tx.revision == 0 and not tx.facts
        yield reader, tx


def _read(positions, ctx):
    with positions.cut(0), _reader(positions) as (reader, tx):
        result = positions.read(ctx, reader, tx)
    return result


def test_s23_explicit_opening(db, ctx):
    positions = _open(db, ctx, 0)
    assert _read(positions, ctx) == (0, 0)
    assert db.execute("SELECT count(*) FROM t4_batch").fetchone() == (0,)
    assert db.execute("SELECT count(*) FROM oms_audit").fetchone() == (0,)
    assert db.execute("SELECT instrument,contracts FROM t4_option_position").fetchall() == [(contract(), 0)]


@pytest.mark.parametrize("quantity", [None, False, "0"], ids=["absent", "boolean", "text"])
def test_s23_invalid_opening(db, ctx, quantity):
    with pytest.raises(RuntimeError, match="^BLOCKED:S23_POSITION_OPENING$"):
        _open(db, ctx, quantity)
    assert db.execute("SELECT to_regclass('t4_option_position')").fetchone() == (None,)


@pytest.mark.parametrize("quantity", [3, -2], ids=["long", "short"])
def test_s23_contract_change(db, ctx, quantity):
    positions = _open(db, ctx, 0)
    with _reader(positions) as (reader, tx):
        assert positions.option.read(reader, tx, 0) == 0
    # Negative fixture only. Change the one real holding, with no report or order.
    assert db.execute("UPDATE t4_option_position SET contracts=%s", (quantity,)).rowcount == 1
    with pytest.raises(AssertionError, match="FAIL:S23_POSITION") as error:
        with positions.cut(0), _reader(positions) as (reader, tx):
            measured = positions.read(ctx, reader, tx)
    assert measured == (0, quantity)
    assert error.value.args[1] == ((0, "CONTRACT", quantity),)
    assert db.execute("SELECT count(*) FROM t4_batch").fetchone() == (0,)


@pytest.mark.parametrize("fault", ["row", "relation", "account", "snapshot", "batch", "connection"])
def test_s23_source_gap(db, ctx, fault):
    positions = _open(db, ctx, 0)
    reason = "POSITION_BINDING"
    if fault == "row":
        db.execute("DELETE FROM t4_option_position")
        reason = "POSITION_MISSING"
    elif fault == "relation":
        db.execute("ALTER TABLE t4_option_position RENAME TO unavailable_position")
        reason = "POSITION_SOURCE"
    elif fault == "account":
        ctx = replace(ctx, portfolio=replace(ctx.portfolio, scope=("SIMULATOR", "B")))
        reason = "STOCK_OPENING"
    elif fault == "snapshot":
        db.execute("UPDATE t4_option_position SET snapshot_id='other-opening'")
    elif fault == "batch":
        positions.stock = replace(positions.stock, batch_relation=(0, 0))
        reason = "STOCK_BATCH_EVIDENCE"
    elif fault == "connection":
        with pytest.raises(RuntimeError, match="^BLOCKED:S23_POSITION_READER$"):
            with positions.cut(0), db.transaction():
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                positions.read(ctx, db, t4._account(db, readonly=True))
        return
    with pytest.raises(RuntimeError, match=f"^BLOCKED:S23_{reason}$"):
        _read(positions, ctx)


@pytest.mark.parametrize("field,value", [
    ("expiry", "2026-03-20"), ("right", "PUT"), ("strike", "11.00"),
    ("multiplier", "37"), ("qty_unit", "SHARE"), ("currency", "HKD"),
    ("underlying", "OTHER"), ("instrument_id", "OTHER-CALL"), ("security_type", "STOCK"),
    ("deliverable", dict(instrument_id="SYNTH", qty="75", qty_unit="SHARE")),
    ("deliverable", dict(instrument_id="SYNTH", qty="100", qty_unit="CONTRACT")),
    ("deliverable", dict(instrument_id="OTHER", qty="100", qty_unit="SHARE")),
], ids=["expiry", "right", "strike", "multiplier", "unit", "currency", "underlying",
        "instrument", "type", "deliverable", "delivery-unit", "delivery-instrument"])
def test_s23_contract_mismatch(db, ctx, field, value):
    positions = _open(db, ctx, 0)
    changed = contract()
    changed[field] = value
    assert db.execute("UPDATE t4_option_position SET instrument=%s", (Jsonb(changed),)).rowcount == 1
    with pytest.raises(RuntimeError, match="^BLOCKED:S23_POSITION_BINDING$"):
        _read(positions, ctx)


@pytest.mark.parametrize("loss", ["row", "late-error", "stock"])
def test_s23_nonzero_then_gap(db, ctx, loss):
    positions = _open(db, ctx, 2)
    if loss == "stock":
        positions.stock = replace(positions.stock, batch_relation=(0, 0))
    with pytest.raises(AssertionError, match="FAIL:S23_POSITION") as error:
        with positions.cut(0):
            with _reader(positions) as (reader, tx):
                measured = positions.read(ctx, reader, tx)
            if loss == "late-error":
                raise OSError("readback unavailable")
            db.execute("DELETE FROM t4_option_position")
            with _reader(positions) as (reader, tx):
                positions.option.read(reader, tx, 0)
    assert error.value.args[1] == ((0, "CONTRACT", 2),)
    assert str(error.value.__cause__) == {
        "row": "BLOCKED:S23_POSITION_MISSING", "late-error": "readback unavailable",
        "stock": "BLOCKED:S23_STOCK_BATCH_EVIDENCE"}[loss]
    if loss != "stock":
        assert measured == (0, 2)
    with pytest.raises(AssertionError, match="FAIL:S23_POSITION"):
        _read(positions, ctx)


def test_s23_nonzero_shares_and_missing_option(db, ctx):
    changed = replace(ctx, portfolio=replace(ctx.portfolio, shares=4))
    positions = _open(db, changed, 0)
    db.execute("DELETE FROM t4_option_position")
    with pytest.raises(AssertionError, match="FAIL:S23_POSITION") as error:
        _read(positions, changed)
    assert error.value.args[1] == ((0, "SHARE", 4),)
    assert str(error.value.__cause__) == "BLOCKED:S23_POSITION_MISSING"


def test_s23_stale_cut(db, ctx):
    positions = _open(db, ctx, 0)
    assert _read(positions, ctx) == (0, 0)
    # Relabeling the unchanged initial database as the first REPORT must fail.
    with pytest.raises(RuntimeError, match="^BLOCKED:S23_POSITION_READER$"):
        with positions.cut(1), _reader(positions) as (reader, tx):
            positions.read(ctx, reader, tx)


def test_s23_reader_lost(db, ctx):
    positions = _open(db, ctx, 0)
    with pytest.raises(RuntimeError, match="^BLOCKED:S23_POSITION_UNAVAILABLE$") as error:
        with positions.cut(0):
            raise OSError("no reader")
    assert str(error.value.__cause__) == "no reader"
