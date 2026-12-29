"""One local SQLite file per synthetic case. No model, network or live adapters."""

import sqlite3
from contextlib import closing

import pytest

from backend.core import personal


def _fill(**changes):
    item = dict(strategy="demo", route="US-S", currency="USD", order_id="O1",
                execution_id="X1", at="2026-01-05T14:30:00.000Z", qty=100,
                price_minor=1000, fee_minor=100)
    return {**item, **changes}


def _mark(price, minute=31):
    return dict(route="US-S", at=f"2026-01-05T14:{minute}:00.000Z", price_minor=price)


@pytest.fixture
def db(tmp_path):
    with closing(sqlite3.connect(tmp_path / "demo.sqlite3", isolation_level=None)) as conn:
        conn.row_factory = sqlite3.Row
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            personal.initialize(conn)
        yield conn


def test_restart_replay_and_fees(db, tmp_path):
    with db:
        db.execute("BEGIN IMMEDIATE")
        assert personal.post(db, _fill()) == "BOOKED"
        assert personal.post(db, _fill()) == "DUPLICATE"
        assert db.in_transaction
    before = personal.snapshot(db)
    assert before["accounts"] == [dict(currency="USD", cash_minor=899900, shares=100),
                                  dict(currency="HKD", cash_minor=1000000, shares=0)]
    assert before["fills"] == [_fill()]
    assert before["metrics"] == [dict(strategy="demo", currency="USD", net_minor=-100,
                                       realized_minor=0, closed_trades=0,
                                       fees_minor=100, return_bps=-1, win_rate_bps=None,
                                       max_drawdown_bps=1)]
    db.close()
    with closing(sqlite3.connect(tmp_path / "demo.sqlite3")) as reader:
        assert personal.snapshot(reader) == before
        with reader:
            reader.execute("BEGIN IMMEDIATE")
            personal.initialize(reader)
            assert personal.post(reader, _fill()) == "DUPLICATE"
        assert personal.snapshot(reader) == before
        assert reader.execute("SELECT securities_debit,fee_debit,cash_credit FROM core_journal").fetchall() == [
            (100000, 100, 100100)]


def test_caller_rollback(db):
    opening = personal.snapshot(db)
    assert opening["metrics"] == opening["fills"] == []
    with pytest.raises(ValueError, match="TRANSACTION_REQUIRED"):
        personal.post(db, _fill())
    with pytest.raises(ValueError, match="EXECUTION_CONFLICT"), db:
        db.execute("BEGIN IMMEDIATE")
        personal.post(db, _fill())
        personal.post(db, _fill(fee_minor=101))
    assert personal.snapshot(db) == opening


@pytest.mark.parametrize("changes,reason", [
    (dict(route="US-C"), "INVALID_STOCK_ROUTE"),
    (dict(route="HK-S"), "CURRENCY_MISMATCH"),
    (dict(route="HK-S", currency="HKD", qty=99), "INVALID_QUANTITY"),
    (dict(route="HK-S", currency="HKD", price_minor=1001), "INVALID_PRICE"),
    (dict(qty=True), "INVALID_QUANTITY"),
    (dict(fee_minor=-1), "INVALID_FEE"),
    (dict(fee_minor=False), "INVALID_FEE"),
    (dict(qty=1000), "INSUFFICIENT_CASH"),
    (dict(at="2026-01-05"), "INVALID_TIMESTAMP"),
    (dict(source="EXTERNAL"), "INVALID_EVENT"),
    (dict(side="SHORT"), "INVALID_EVENT"),
    (dict(side="SELL"), "NO_POSITION"),
])
def test_invalid_input_keeps_cash(db, changes, reason):
    before = personal.snapshot(db)
    with pytest.raises(ValueError, match=reason), db:
        db.execute("BEGIN IMMEDIATE")
        personal.post(db, _fill(**changes))
    assert personal.snapshot(db) == before


def test_independent_strategies_and_currencies(db):
    with db:
        db.execute("BEGIN IMMEDIATE")
        personal.post(db, _fill())
        personal.post(db, _fill(strategy="other", order_id="O2", execution_id="X2", qty=10, fee_minor=0))
        personal.post(db, _fill(route="HK-S", currency="HKD", order_id="H", execution_id="H1",
                                at="2026-01-05T03:59:00.000Z", price_minor=2000, fee_minor=25))
        assert personal.mark(db, _mark(1100)) == "MARKED"
        assert personal.mark(db, _mark(900, 32)) == "MARKED"
        assert personal.mark(db, _mark(1100)) == "DUPLICATE"
    view = personal.snapshot(db)
    usd, hkd = view["accounts"]
    assert (usd["cash_minor"], usd["shares"]) == (889900, 110)
    assert (hkd["cash_minor"], hkd["shares"]) == (799975, 100)
    rows = {(m["strategy"], m["currency"]): m for m in view["metrics"]}
    assert len(rows) == 3
    assert rows["demo", "USD"] == dict(strategy="demo", currency="USD", net_minor=-10100,
                                        realized_minor=0, closed_trades=0,
                                        return_bps=-101, fees_minor=100, win_rate_bps=None,
                                        max_drawdown_bps=198)
    assert rows["other", "USD"]["net_minor"] == -1000
    assert rows["demo", "HKD"]["net_minor"] == -25


def _sell(buy, number, qty, price):
    return dict(buy, side="SELL", order_id=f"S{number}", execution_id=f"SX{number}",
                at=_mark(price, 30 + number)["at"], qty=qty, price_minor=price)


@pytest.mark.parametrize("route,ccy,qty,entry,part,p1,quote,p2,cash,realized,net", [
    ("US-S", "USD", 10, 1000, 4, 1018, 1020, 988, 993872, -68, -8),
    ("HK-S", "HKD", 200, 2000, 100, 2030, 2040, 1970, 802800, 2850, 6800),
])
def test_split_exit_and_restart(db, tmp_path, route, ccy, qty, entry, part, p1, quote, p2,
                                cash, realized, net):
    buy = _fill(route=route, currency=ccy, qty=qty, price_minor=entry)
    first = _sell(buy, 1, part, p1)
    last = _sell(buy, 2, qty - part, p2)
    with db:
        db.execute("BEGIN IMMEDIATE")
        assert personal.post(db, buy) == "BOOKED"
        assert personal.post(db, first) == "BOOKED"
        assert personal.mark(db, dict(_mark(quote), route=route)) == "MARKED"
        assert personal.post(db, first) == "DUPLICATE"
    partial = personal.snapshot(db)
    assert dict(currency=ccy, shares=qty - part, cash_minor=cash) in partial["accounts"]
    row, = partial["metrics"]
    assert (row["fees_minor"], row["realized_minor"], row["net_minor"]) == (200, realized, net)
    assert row["closed_trades"] == 0 and row["win_rate_bps"] is None
    db.close()
    with closing(sqlite3.connect(tmp_path / "demo.sqlite3", isolation_level=None)) as reopened:
        assert personal.snapshot(reopened) == partial
        with reopened:
            reopened.execute("BEGIN IMMEDIATE")
            assert personal.post(reopened, first) == "DUPLICATE"
            assert personal.post(reopened, last) == "BOOKED"
        final = personal.snapshot(reopened)
        assert final["fills"] == [buy, first, last]
        assert dict(currency=ccy, shares=0, cash_minor=999700) in final["accounts"]
        row, = final["metrics"]
        assert row["net_minor"] == row["realized_minor"] == -300
        assert (row["fees_minor"], row["closed_trades"], row["win_rate_bps"]) == (300, 1, 0)
        assert reopened.execute(
            "SELECT securities_debit, fee_debit, cash_credit FROM core_journal "
            "WHERE kind='SELL' ORDER BY seq").fetchall() == [
                (-part * p1, 100, 100 - part * p1),
                (-(qty - part) * p2, 100, 100 - (qty - part) * p2)]
        with reopened:
            reopened.execute("BEGIN IMMEDIATE")
            assert personal.post(reopened, first) == "DUPLICATE"
            assert personal.post(reopened, last) == "DUPLICATE"
        assert personal.snapshot(reopened) == final


def test_full_exit_by_currency_and_closed_samples(db):
    us = _fill(qty=10)
    hk = _fill(route="HK-S", currency="HKD", qty=200, price_minor=2000,
               order_id="HK", execution_id="HK1")
    with db:
        db.execute("BEGIN IMMEDIATE")
        personal.post(db, us)
        personal.post(db, hk)
        personal.post(db, _sell(us, 1, 10, 1020))  # Exactly flat after fees.
        personal.post(db, _sell(hk, 2, 200, 2030))
        personal.mark(db, _mark(None, 33))  # Flat, no price needed.
    view = personal.snapshot(db)
    rows = {m["currency"]: m for m in view["metrics"]}
    for ccy, pnl, rate in (("USD", 0, 0), ("HKD", 5800, 10000)):
        row = rows[ccy]
        assert (row["realized_minor"], row["net_minor"], row["fees_minor"]) == (pnl, pnl, 200)
        assert (row["closed_trades"], row["win_rate_bps"]) == (1, rate)
        assert dict(currency=ccy, cash_minor=1000000 + pnl, shares=0) in view["accounts"]


def test_fractional_entry_fee_and_missing_quote(db):
    buy = _fill(qty=3)
    with db:
        db.execute("BEGIN IMMEDIATE")
        personal.post(db, buy)
        for i, realized in enumerate((-33, -67, -100), start=1):
            personal.post(db, _sell(buy, i, 1, 1100))
            personal.mark(db, _mark(None, 30 + i))
            row, = personal.snapshot(db)["metrics"]
            assert (row["realized_minor"], row["fees_minor"]) == (realized, 100 * (i + 1))
            if i < 3:
                assert row["net_minor"] is row["win_rate_bps"] is None
        assert row["net_minor"] == -100 and row["max_drawdown_bps"] is None
        assert row["closed_trades"] == 1 and row["win_rate_bps"] == 0


def test_exit_rejections_and_rollback(db):
    buy = _fill(qty=10)
    sale = _sell(buy, 1, 4, 1018)
    with db:
        db.execute("BEGIN IMMEDIATE")
        personal.post(db, buy)
        personal.post(db, sale)
    before = personal.snapshot(db)
    next_sale = _sell(buy, 2, 6, 988)
    for item, reason in [
        (dict(next_sale, qty=7), "INSUFFICIENT_SHARES"),
        (dict(next_sale, strategy="other"), "NO_POSITION"),
        (dict(next_sale, route="HK-S", currency="HKD", qty=100, price_minor=2000), "NO_POSITION"),
        (dict(next_sale, qty=-1), "INVALID_QUANTITY"),
        (dict(next_sale, qty=True), "INVALID_QUANTITY"),
        (dict(next_sale, side="BUY"), "INVALID_EVENT"),
        (dict(sale, fee_minor=101), "EXECUTION_CONFLICT"),
        (dict(next_sale, execution_id=buy["execution_id"]), "EXECUTION_CONFLICT"),
        (dict(next_sale, order_id=sale["order_id"]), "ORDER_ALREADY_FILLED"),
    ]:
        with db:
            db.execute("BEGIN IMMEDIATE")
            with pytest.raises(ValueError, match=reason):
                personal.post(db, item)
        assert personal.snapshot(db) == before
    with pytest.raises(RuntimeError, match="OMS_FAILED"), db:
        db.execute("BEGIN IMMEDIATE")
        assert personal.post(db, next_sale) == "BOOKED"
        raise RuntimeError("OMS_FAILED")
    assert personal.snapshot(db) == before


def test_missing_price_and_recovery(db):
    with db:
        db.execute("BEGIN IMMEDIATE")
        personal.post(db, _fill())
        personal.mark(db, _mark(None))
    metric, = personal.snapshot(db)["metrics"]
    assert metric["net_minor"] is metric["return_bps"] is metric["max_drawdown_bps"] is None
    assert metric["fees_minor"] == 100
    with db:
        db.execute("BEGIN IMMEDIATE")
        personal.mark(db, _mark(1100, 32))
    metric, = personal.snapshot(db)["metrics"]
    assert metric["net_minor"] == 9900 and metric["return_bps"] == 99
    assert metric["max_drawdown_bps"] is metric["win_rate_bps"] is None


def test_original_keys_and_mark_order(db):
    with db:
        db.execute("BEGIN IMMEDIATE")
        personal.post(db, _fill())
        personal.mark(db, _mark(1100))
    before = personal.snapshot(db)
    for item, reason in [
        (_fill(execution_id="X2"), "ORDER_ALREADY_FILLED"),
        (_fill(order_id="H1", route="HK-S", currency="HKD"), "EXECUTION_CONFLICT"),
    ]:
        with pytest.raises(ValueError, match=reason), db:
            db.execute("BEGIN IMMEDIATE")
            personal.post(db, item)
    for tick, reason in [(_mark(900), "MARK_CONFLICT"), (_mark(900, 29), "TIME_REGRESSION")]:
        with pytest.raises(ValueError, match=reason), db:
            db.execute("BEGIN IMMEDIATE")
            personal.mark(db, tick)
    assert personal.snapshot(db) == before


@pytest.mark.parametrize("damage", [
    "DELETE FROM core_journal",
    "DELETE FROM core_book",
    "UPDATE core_journal SET fee_debit=0, cash_credit=securities_debit",
    "UPDATE core_journal SET fingerprint='wrong'",
])
def test_incomplete_history_stops_reads_and_writes(db, damage):
    with db:
        db.execute("BEGIN IMMEDIATE")
        personal.post(db, _fill())
        db.execute(damage)
    with pytest.raises(ValueError):
        personal.snapshot(db)
    with pytest.raises(ValueError), db:
        db.execute("BEGIN IMMEDIATE")
        personal.post(db, _fill())
