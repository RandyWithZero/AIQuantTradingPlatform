"""Core-only controls with its independent, pre-accepted two-order fixture."""
import json
import subprocess
import sys

import pytest

from tests.core_markets.conftest import Scenario

from .plan import HERE, STOCKS, report, wire


def delivery(route, mode):
    case = route + "-" + mode
    plan = json.loads((HERE / "join" / (case + ".json")).read_bytes())
    stock = Scenario(route)
    assert stock.binding["quote_hash"] == plan["quote_sha256"]
    return stock.fill(execution_id=plan["execution_id"], event_id="E-" + case,
                      report_id="M-" + case, sequence=plan["sequence"],
                      qty_delta=plan["qty_delta"], price_minor=plan["price_minor"])


def exercise(account, message, code):
    if message["source"] == "VERIFIED_SNAPSHOT":
        account.snapshot(message)
    else:
        account.send(message)
    result = account.step()
    assert result["code"] == code
    return result


def three(account, message):
    booked = exercise(account, message, "BOOKED")
    alias = json.loads(message["raw"])
    for key in ("event_id", "report_id"):
        alias[key] += "-D"
    for repeat in (message, dict(message, raw=wire(alias))):
        assert exercise(account, repeat, "DUPLICATE")["balances"] == booked["balances"]
    return booked["balances"]


def cut(route):
    doc = (HERE / "cut" / (route + ".json")).read_bytes()
    return dict(Scenario(route).cut(), raw=doc)


@pytest.mark.parametrize("mode", ["FULL", "LOST", "CANCEL"])
def test_two_currency_ledger(account, mode):
    full = mode == "FULL"
    for route in STOCKS:
        balances = three(account, delivery(route, mode))
    assert balances["cash"] == ({"USD": 90000, "HKD": 600000} if full else {"USD": 96004, "HKD": 800500})
    assert balances["shares"] == ({"US-S": 10, "HK-S": 200} if full else {"US-S": 4, "HK-S": 100})
    assert balances["reserved"] == ({"USD": 0, "HKD": 0} if full else {"USD": 6000, "HKD": 200000})
    assert balances["total_value"] is balances["fx_as_of"] is None
    report(mode, partial_or_full=balances)
    if mode == "CANCEL":
        for route in reversed(STOCKS):
            cancel = Scenario(route).delivery(dict(kind="CANCELLED", sequence=4,
                                                   event_id="EC-" + route, report_id="MC-" + route))
            assert exercise(account, cancel, "STATUS")["balances"] == balances
            balances = exercise(account, cut(route), "RELEASE")["balances"]
            assert exercise(account, cut(route), "SNAPSHOT_REPLAY")["balances"] == balances
        assert balances["reserved"] == {"USD": 0, "HKD": 0}
        assert [r["released"] for r in account.audit() if r["code"] == "RELEASE"] == [200000, 6000]
    booked = [r for r in account.audit() if r["code"] == "BOOKED"]
    assert len(booked) == 2
    for row, cost in zip(booked, (10000, 400000) if full else (3996, 199500), strict=True):
        assert row["debit_cost"] == row["credit_cash"] == cost
    report(mode, ledger=account.audit())


@pytest.mark.parametrize("route", STOCKS)
def test_bad_cut(account, route):
    for stock in STOCKS:
        exercise(account, delivery(stock, "CANCEL"), "BOOKED")
    if route == "US-S":
        exercise(account, cut("HK-S"), "RELEASE")
    before = account.step()["balances"]
    message = cut(route)
    doc = json.loads(message["raw"])
    doc["cash"][doc["currency"]] += 1
    result = exercise(account, dict(message, raw=wire(doc)), "CASH_MISMATCH")
    assert result["balances"] == before and result["frozen"] == "CASH_MISMATCH"
    account.snapshot(message)
    pending = account.step()
    assert pending["pending"] == 1 and pending["balances"] == before
    report(route + "-BAD-CUT", result=result, pending=pending)


@pytest.mark.parametrize("route", STOCKS)
@pytest.mark.parametrize("raw", [True, False], ids=["X1-RAW", "MISSING"])
def test_missing_acceptance(account, route, raw):
    message = delivery(route, "LOST")
    if raw:
        message["raw"] = (HERE / "x1" / (route + ".fill.json")).read_bytes()
    before = account.step()["balances"]
    result = exercise(account, dict(message, acceptance=None), "MISSING_ACCEPTANCE")
    assert result["frozen"] == "MISSING_ACCEPTANCE" and result["balances"] == before
    report("X1-" + route + "-RAW" if raw else route + "-MISSING", result=result)


@pytest.mark.parametrize("first", STOCKS)
def test_cross_market_execution_key(account, first):
    def original(route):
        raw = (HERE / "x1" / (route + ".core-projection.json")).read_bytes()
        return dict(Scenario(route).fill(), raw=raw)

    before = three(account, original(first))
    second = next(route for route in STOCKS if route != first)
    end = exercise(account, original(second), "EXECUTION_CONFLICT")
    assert end["balances"] == before and end["frozen"] == "EXECUTION_CONFLICT"
    assert before["cash"] == ({"USD": 96004, "HKD": 1000000} if first == "US-S"
                              else {"USD": 100000, "HKD": 800500})
    report("X1-" + first + "-FIRST", ledger=account.audit())


# Crash a child client only. Its original inbox delivery must survive either exit.
CLIENT = """
import os, sys, psycopg
from backend.core.markets.journal import recover
from tests.core_markets.conftest import ACCESS, DSN

class Client(psycopg.Connection):
    def execute(self, sql, *args, **kwargs):
        result = super().execute(sql, *args, **kwargs)
        if sql.startswith('INSERT INTO core_receipt') and sys.argv[2] == 'receipt':
            os._exit(71)
        return result

with Client.connect(DSN, options='-c search_path=' + sys.argv[1], autocommit=True) as db:
    with db.transaction():
        assert recover(db, ACCESS)['code'] == 'BOOKED'
    os._exit(72)
"""


@pytest.mark.parametrize("route", STOCKS)
@pytest.mark.parametrize("phase", ["receipt", "committed"])
def test_t4_client_exit(account, route, phase):
    msg = delivery(route, "LOST")
    account.send(msg)
    child = subprocess.run([sys.executable, "-c", CLIENT, account.schema, phase], timeout=30)
    committed = phase == "committed"
    assert child.returncode == (72 if committed else 71)
    assert account.db.execute("SELECT received,applied FROM core_account").fetchone() == (1, int(committed))
    assert len(account.audit()) == int(committed)
    assert account.step()["code"] == ("IDLE" if committed else "BOOKED")
    exercise(account, msg, "DUPLICATE")
    assert [r["code"] for r in account.audit()] == ["BOOKED", "DUPLICATE"]
    report(route + "-T4", phase=phase, client_exit=child.returncode, ledger=account.audit())
