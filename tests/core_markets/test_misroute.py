"""Reproduce the two route variants of the cross-market hold for every sample."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from backend.core.markets.journal import receive, recover


HISTORIES = json.loads(Path(__file__).with_name("trials.json").read_bytes())
EXAMPLES = json.loads(Path("contracts/market-v2/examples.json").read_bytes())


def offline(option, route):
    case = HISTORIES[option]
    event_id, kind, at, qty = case["history"][1]
    event = dict(event_id=event_id, kind=kind, at=at, contracts=qty, contract_id=option,
                 currency=case["currency"], trace_id=EXAMPLES[option]["trace_id"],
                 calendar_version=case["calendar"], source="OFFLINE_SAMPLE")
    return dict(callback="OFFLINE", route=route, source="OFFLINE_SAMPLE",
                acceptance=None, raw=json.dumps(event).encode())


def tables(db):
    return [db.execute("SELECT * FROM " + table + " ORDER BY 1").fetchall()
            for table in ("core_account", "core_delivery", "core_receipt")]


def rejections(db):
    return db.execute("""SELECT environment, account_id, callback, route, source, raw, reason
                         FROM offline_rejection ORDER BY id""").fetchall()


@pytest.mark.parametrize("option", ["US-P", "HK-P", "US-C", "HK-C"])
@pytest.mark.parametrize("target", ["control", "option", "stock"])
def test_misroute(account, stock_pair, option, target):
    first = stock_pair[option[:2]]
    other = stock_pair["HK" if option.startswith("US") else "US"]
    account.send(first.fill())
    assert account.step()["code"] == "BOOKED"
    before = tables(account.db)
    expected = []
    if target != "control":
        route = option if target == "option" else first.route
        item = offline(option, route)
        assert account.send(item) == "OFFLINE_REJECTED"
        expected.append(("SIMULATOR", "A", "OFFLINE", route, "OFFLINE_SAMPLE",
                         item["raw"], "OFFLINE_REJECTED"))
    with account.connect() as reader:
        assert tables(reader) == before
        assert rejections(reader) == expected
        assert account.send(other.fill()) == 2
        with reader.transaction():
            result = recover(reader, account.access)
    print("ISOLATION", option, target, "unchanged", len(expected), "audit", result)
    assert (result["code"], result["pending"], result["frozen"]) == ("BOOKED", 0, None)
    assert result["balances"]["cash"] == {"USD": 96020, "HKD": 800500}


@pytest.mark.parametrize("fault,expected", [
    ("inner_only", "MISSING_ACCEPTANCE"),
    ("unknown", "SOURCE_UNTRUSTED"),
    ("route_only", "ROUTE_MISMATCH"),
    ("stock_disguised", "SOURCE_UNTRUSTED"),
    ("conflicting_proof", "SOURCE_UNTRUSTED"),
    ("changed_quantity", "SOURCE_UNTRUSTED"),
    ("duplicate_field", "SOURCE_UNTRUSTED"),
    ("no_plan", "SOURCE_UNTRUSTED"),
])
def test_unconfirmed_source_fails_closed(account, stock, fault, expected):
    option = stock.route[:2] + "-P"
    item = offline(option, stock.route)
    if fault == "inner_only":
        item["source"] = "LOCAL_SIM"
    elif fault == "unknown":
        item["source"] = "UNKNOWN"
    elif fault == "route_only":
        item = stock.fill() | {"route": option}
    elif fault == "stock_disguised":
        item = stock.fill(source="OFFLINE_SAMPLE") | {"source": "OFFLINE_SAMPLE", "acceptance": None}
    elif fault == "conflicting_proof":
        item["acceptance"] = stock.fill()["acceptance"]
    elif fault == "changed_quantity":
        item["raw"] = json.dumps(json.loads(item["raw"]) | {"contracts": True}).encode()
    elif fault == "duplicate_field":
        item["raw"] = b'{"source":"LOCAL_SIM",' + item["raw"][1:]
    elif fault == "no_plan":
        account.access = replace(account.access, offline_digests=frozenset())
    initial = account.step()["balances"]
    assert account.send(item) == 1
    result = account.step()
    print("UNCONFIRMED", stock.route, fault, expected, result)
    assert result["code"] == result["frozen"] == expected
    assert result["balances"] == initial
    assert rejections(account.db) == []
    account.send(stock.fill())
    assert account.step()["pending"] == 1


def test_no_stock_lock_or_queue_drain(account, stock):
    account.send(stock.fill())
    before = tables(account.db)
    item = offline(stock.route[:2] + "-C", stock.route)
    with account.connect() as worker, worker.transaction():
        worker.execute("SELECT * FROM core_account FOR UPDATE")
        account.db.execute("SET lock_timeout='1s'")
        for _ in range(2):
            assert account.send(item) == "OFFLINE_REJECTED"
        assert tables(worker) == before
        assert len(rejections(worker)) == 2
    assert account.step()["code"] == "BOOKED"


def test_rejection_transaction_and_scope(account):
    item = offline("US-P", "HK-S")
    before = tables(account.db)
    with pytest.raises(ValueError, match="FORBIDDEN"), account.db.transaction():
        receive(account.db, replace(account.access, scope=("SIMULATOR", "B")), **item)
    with account.db.transaction(force_rollback=True):
        assert receive(account.db, account.access, **item) == "OFFLINE_REJECTED"
        assert len(rejections(account.db)) == 1
    assert tables(account.db) == before and rejections(account.db) == []
