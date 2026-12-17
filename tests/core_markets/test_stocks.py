import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier

import pytest

from backend.core.markets.journal import receive, recover


def check(account, delivery, expected):
    if delivery["source"] == "VERIFIED_SNAPSHOT":
        account.snapshot(delivery)
    else:
        account.send(delivery)
    result = account.step()
    print("CORE02", delivery["route"], expected, result)
    assert result["code"] == expected
    return result["balances"]


def changed(delivery, field="raw", **updates):
    return delivery | {field: json.dumps(json.loads(delivery[field]) | updates).encode()}


def test_two_currencies(account):
    from backend.core.markets.stocks import Book

    initial = account.step()["balances"]
    assert initial == Book().balances()
    assert initial["cash"] == {"USD": 100000, "HKD": 1000000}
    assert initial["available"] == {"USD": 90000, "HKD": 600000}
    assert initial["fx_as_of"] is initial["total_value"] is None


@pytest.mark.parametrize("numbers", [(1, 2), (2, 1)])
def test_rebuild_and_late_aliases(account, stock, numbers):
    us = stock.route == "US-S"
    for n in numbers:
        first = check(account, stock.fill(n), "BOOKED")
        assert check(account, stock.fill(n), "DUPLICATE") == first
    alias = stock.fill(1, event_id="new", report_id="alias", sequence=8)
    end = check(account, alias, "DUPLICATE")
    assert end["cash"] == ({"USD": 90050, "HKD": 1000000} if us else
                           {"USD": 100000, "HKD": 601000})
    assert end["shares"][stock.route] == stock.full
    assert end["reserved"][stock.currency] == 0
    assert check(account, stock.fill(2, event_id="late", report_id="alias"), "REPORT_CONFLICT") == end
    batches = [r for r in account.audit() if r["code"] == "BOOKED"]
    assert len(batches) == 2
    assert all(r["debit_cost"] == r["credit_cash"] == r["qty_delta"] * stock.price
               and r["currency"] == stock.currency for r in batches)


def test_cross_market_alias(account, stock):
    other = type(stock)("HK-S" if stock.route == "US-S" else "US-S")
    check(account, stock.fill(), "BOOKED")
    both = check(account, other.fill(), "BOOKED")
    assert both["cash"] == {"USD": 96020, "HKD": 800500}
    assert both["reserved"] == {"USD": 6000, "HKD": 200000}
    assert both["shares"] == {"US-S": 4, "HK-S": 100}
    duplicate_id = other.fill(2, execution_id="X" + stock.route + "1")
    assert check(account, duplicate_id, "EXECUTION_CONFLICT") == both


def test_verified_cancel_once(account, stock):
    first = check(account, stock.fill(), "BOOKED")
    status = stock.delivery(dict(kind="CANCELLED", event_id="EC", report_id="MC", sequence=10))
    assert check(account, status, "STATUS") == first
    assert check(account, stock.cut(False, snapshot_id="W11"), "MATCH") == first
    released = check(account, stock.cut(), "RELEASE")
    assert released["cash"] == first["cash"]
    assert released["reserved"][stock.currency] == 0
    assert check(account, stock.cut(), "SNAPSHOT_REPLAY") == released
    assert check(account, stock.cut(snapshot_id="W16"), "MATCH") == released
    assert check(account, stock.fill(), "DUPLICATE") == released
    assert check(account, stock.fill(2), "LATE_FILL") == released
    assert [r["released"] for r in account.audit() if r["code"] == "RELEASE"] == [
        6000 if stock.route == "US-S" else 200000]


@pytest.mark.parametrize("column,code", [
    ("cash", "CASH_MISMATCH"), ("shares", "SHARES_MISMATCH"),
    ("reserved", "RESERVED_MISMATCH"), ("executions", "EXECUTIONS_MISMATCH"),
    ("reservation_id", "RESERVATION_MISMATCH"),
])
def test_freeze_backlog(account, stock, column, code):
    first = check(account, stock.fill(), "BOOKED")
    cut = stock.cut()
    data = json.loads(cut["raw"])
    if column == "reservation_id":
        data[column] = "R-OTHER"
    elif column == "executions":
        data[column] = {}
    else:
        data[column][stock.route if column == "shares" else stock.currency] += 1
    assert check(account, changed(cut, **data), code) == first
    account.send(stock.fill(2))
    account.snapshot(stock.cut())
    with account.connect() as db, db.transaction():
        assert recover(db, account.access) == dict(
            code="FROZEN", balances=first, frozen=code, applied=2, pending=2)
    assert len(account.audit()) == 2


@pytest.mark.parametrize("fault,code", [
    (lambda s: s.fill() | {"acceptance": None}, "MISSING_ACCEPTANCE"),
    (lambda s: changed(s.fill(), "acceptance", consumed=1), "ACCEPTANCE_MISMATCH"),
    (lambda s: changed(s.fill(), "acceptance", mapped=False), "ACCEPTANCE_MISMATCH"),
    (lambda s: s.fill() | {"source": "OTHER"}, "SOURCE_UNTRUSTED"),
    (lambda s: s.fill() | {"route": "HK-P"}, "ROUTE_MISMATCH"),
    (lambda s: s.fill() | {"raw": b'{"x":1,"x":1}'}, "INVALID_DOCUMENT"),
    (lambda s: s.fill(currency="EUR"), "BINDING_MISMATCH"),
    (lambda s: s.fill(account_id="B"), "BINDING_MISMATCH"),
    (lambda s: s.fill(quote_hash="substitute"), "BINDING_MISMATCH"),
    (lambda s: s.fill(reference="other"), "BINDING_MISMATCH"),
    (lambda s: s.fill(side="SELL"), "BINDING_MISMATCH"),
    (lambda s: s.fill(price_minor=s.limit+5), "PRICE_INVALID"),
    (lambda s: s.fill(qty_delta=s.full+1), "QUANTITY_INVALID"),
    (lambda s: s.fill(qty_delta=True), "FILL_INVALID"),
    (lambda s: s.fill(execution_id=""), "FILL_INVALID"),
    (lambda s: s.fill(fee_minor=1), "FEE_UNSUPPORTED"),
    (lambda s: s.fill(kind="CORRECTION"), "CORRECTION_REVIEW"),
    (lambda s: s.cut() | {"source": "LOCAL_SIM"}, "REPORT_INVALID"),
])
def test_reject(account, stock, fault, code):
    before = account.step()["balances"]
    delivery = fault(stock)
    assert check(account, delivery, code) == before
    assert account.db.execute("SELECT raw FROM core_delivery").fetchone() == (delivery["raw"],)
    assert account.step()["frozen"] == code


@pytest.mark.parametrize("access", [dict(permitted=False), dict(scope=("SIMULATOR", "B")),
                                    dict(live_enabled=True), dict(allow_options=0)])
def test_forbidden(account, stock, access):
    with pytest.raises(ValueError, match="FORBIDDEN"), account.db.transaction():
        receive(account.db, replace(account.access, **access), **stock.fill())
    assert account.step()["applied"] == 0


@pytest.mark.parametrize("damage", [
    "DELETE FROM core_receipt",
    "UPDATE core_receipt SET audit = audit - 'credit_cash'",
    "UPDATE core_delivery SET acceptance = NULL",
    "UPDATE core_account SET applied = 0",
    "DELETE FROM core_receipt; UPDATE core_account SET applied = 0",
    "UPDATE core_account SET chain = ''",
])
def test_lost_history(account, stock, damage):
    check(account, stock.fill(), "BOOKED")
    account.db.execute(damage)
    account.snapshot(stock.cut())
    for _ in range(2):
        assert account.step() == dict(code="HISTORY_INVALID", balances=None)
    assert all("released" not in row for row in account.audit())


def test_parallel_workers(account, stock):
    account.send(stock.fill())
    account.send(stock.fill())
    start = Barrier(2)

    def consume(_):
        with account.connect() as db, db.transaction():
            start.wait(timeout=10)
            return recover(db, account.access)["code"]

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(consume, [0, 1])) == ["BOOKED", "DUPLICATE"]
    assert account.step()["balances"]["shares"][stock.route] == stock.qty


@pytest.mark.parametrize("phase", ["receipt", "before_commit", "after_commit"])
def test_process_exit(account, stock, phase):
    account.send(stock.fill())
    # Stop the writer after INSERT, before cursor UPDATE, by interrupting the client.
    script = """
import os, sys, psycopg
from backend.core.markets.journal import Access, recover
dsn, schema, phase = sys.argv[1:]
class Writer(psycopg.Connection):
    def execute(self, sql, *args, **kwargs):
        result = super().execute(sql, *args, **kwargs)
        if sql.startswith("INSERT INTO core_receipt") and phase == "receipt":
            os._exit(73)
        return result
with Writer.connect(dsn, options="-c search_path=" + schema, autocommit=True) as db:
    with db.transaction():
        assert recover(db, Access(("SIMULATOR","A"), True, False, False))["code"] == "BOOKED"
        if phase == "before_commit":
            os._exit(73)
    os._exit(73)
"""
    result = subprocess.run([sys.executable, "-c", script, account.dsn, account.schema, phase],
                            timeout=15)
    assert result.returncode == 73
    assert len(account.audit()) == int(phase == "after_commit")
    assert account.step()["code"] == ("IDLE" if phase == "after_commit" else "BOOKED")
    check(account, stock.fill(), "DUPLICATE")
    assert [r["code"] for r in account.audit()] == ["BOOKED", "DUPLICATE"]


def test_snapshot_requires_separate_authority(account, stock):
    check(account, stock.fill(), "BOOKED")
    with pytest.raises(ValueError, match="FORBIDDEN"):
        account.send(stock.cut())
    initial = check(account, stock.cut(False), "MATCH")
    assert check(account, stock.cut(), "SNAPSHOT_CONFLICT") == initial
    assert all("released" not in row for row in account.audit())


def test_execution_price_conflict(account, stock):
    initial = check(account, stock.fill(), "BOOKED")
    assert check(account, stock.fill(event_id="new", report_id="new", price_minor=stock.limit),
                 "EXECUTION_CONFLICT") == initial


def test_alias_and_reused_event(account, stock):
    initial = check(account, stock.fill(), "BOOKED")
    assert check(account, stock.fill(event_id="alias", sequence=5), "DUPLICATE") == initial
    assert check(account, stock.fill(event_id="alias", sequence=6), "EVENT_CONFLICT") == initial


@pytest.mark.parametrize("field,value,code", [("qty_delta", 1, "QUANTITY_INVALID"),
                                             ("price_minor", 1998, "PRICE_INVALID"),
                                             ("qty_unit", "LOT", "BINDING_MISMATCH")])
def test_hk_units(account, hong_kong, field, value, code):

    hk = hong_kong
    assert check(account, hk.fill(**{field: value}), code)["shares"]["HK-S"] == 0
