"""Fixed stock delisting regressions. All amounts below are local minor units."""

import json
from dataclasses import replace
from decimal import Decimal
from unittest.mock import patch

import pytest

from backend.backtest import delisting, micro
from backend.backtest.recovery import resume, save_after_buy


@pytest.fixture(params=["US-S", "HK-S"])
def route(request):
    return request.param


@pytest.fixture(params=[False, True], ids=["strategy", "hold"])
def benchmark(request):
    return request.param


@pytest.mark.parametrize("route,size,price,cash,paid,equity,loss", [
    ("US-S", 10, 8000, 898880, 80000, 978880, 21120),
    ("HK-S", 100, 800, 898900, 80000, 978900, 21100),
])
@pytest.mark.parametrize("scenario", ["settled", "unknown"])
def test_terminal_books(route, size, price, cash, paid, equity, loss, scenario, benchmark):
    original = micro.replay(route, micro.sample(route), benchmark=benchmark)
    events = delisting.tape(route, scenario)
    confirmed = scenario == "settled"
    assert events[3].kind == "D" and events[3].price == (price if confirmed else None)
    continuous, restored = delisting.replay_pair(route, scenario, benchmark=benchmark)
    assert continuous == restored
    for result in (continuous, restored):
        assert result.initial == 1000000
        assert result.points[:3] == original.points[:3]
        assert [p.event for p in result.points] == [route[0] + str(i) for i in range(1, 5)]
        assert [p.signal for p in result.points] == [None, size, None, None]
        buy, end = result.points[2:]
        assert result.trades == [buy.trade] and buy.trade.shares == size
        assert (buy.cash, buy.shares, buy.fees) == (cash, size, 100)
        assert end.trade is None and end.fees == buy.fees
        assert result.turnover == Decimal(size * buy.trade.price) / result.initial
        assert end.at == events[3].available and end.source_hash
        if confirmed:
            assert end.reason is None and end.shares == 0
            assert end.cash - buy.cash == paid == size * price
            assert end.cash == end.equity == equity
            assert result.profit == -loss
            assert result.drawdown == Decimal(loss) / result.initial
        else:
            assert end.reason == "SETTLEMENT_UNKNOWN"
            assert (end.cash, end.shares) == (cash, size)
            assert end.equity is result.profit is result.drawdown is None


@pytest.mark.parametrize("scenario", ["settled", "unknown"])
def test_redelivery_and_conflict(route, benchmark, scenario):
    events = delisting.tape(route, scenario)
    buy, terminal, later = events[2:]
    saved = save_after_buy(route, events[:3], benchmark=benchmark)
    expected = micro.replay(route, events, benchmark=benchmark)
    # Out-of-order, repeated delivery with a valid but much higher fifth quote.
    repeated = (terminal, buy, replace(later, price=2 * later.price), terminal, buy, terminal)
    assert micro.replay(route, events[:2] + repeated, benchmark=benchmark) == expected
    with patch.object(micro, "estimate", wraps=micro.estimate) as estimate:
        assert resume(route, saved, repeated, benchmark=benchmark) == expected
        estimate.assert_not_called()
    conflict = (terminal, replace(terminal, price=1))
    with pytest.raises(ValueError, match="conflicting event id"):
        micro.replay(route, events[:3] + conflict, benchmark=benchmark)
    with pytest.raises(ValueError, match="conflicting event id"):
        resume(route, saved, conflict, benchmark=benchmark)


def test_confirmed_zero_is_not_missing(route, monkeypatch):
    monkeypatch.setitem(delisting.PAYOUT_MINOR, route, 0)
    row = delisting.market(route)["scenarios"]["settled"]
    assert row["price_minor"] == row["comparison_minor"] == 0
    for book in ("strategy", "hold"):
        for ledger in row[book].values():
            assert ledger["pending_shares"] == ledger["shares"] == ledger["settlement_minor"] == 0
            assert ledger["reason"] is None
            assert ledger["equity_minor"] == ledger["cash_minor"]
            assert ledger["net_minor"] == ledger["cash_minor"] - 1000000


def test_command_separates_pending_and_paid(capsys):
    delisting.main()
    report = json.loads(capsys.readouterr().out)
    assert set(report["markets"]) == {"US-S", "HK-S"}
    for route, ccy, size, cash, net, drawdown, cutoff in (
        ("US-S", "USD", 10, 898880, -21120, "2.112%", "2026-03-06T14:33:00.002Z"),
        ("HK-S", "HKD", 100, 898900, -21100, "2.110%", "2026-01-05T05:01:00.002Z"),
    ):
        market = report["markets"][route]
        assert market["currency"] == ccy
        paid, unknown = (market["scenarios"][key] for key in ("settled", "unknown"))
        assert paid["comparison_minor"] == 0 and unknown["comparison_minor"] is None
        assert unknown["price_minor"] is None
        for book in ("strategy", "hold"):
            for case in (paid, unknown):
                assert case[book]["continuous"] == case[book]["resumed"]
                ledger = case[book]["continuous"]
                assert ledger["fees_minor"] == 100
                assert ledger["points"][-1]["at"] == cutoff
                assert ledger["points"][-1]["trade"] is None
            done = paid[book]["continuous"]
            pending = unknown[book]["continuous"]
            assert done["points"][:3] == pending["points"][:3]
            assert done["points"][3]["source_hash"] != pending["points"][3]["source_hash"]
            assert done["settlement_minor"] == 80000
            assert done["cash_minor"] == done["equity_minor"] == cash + 80000
            assert done["net_minor"] == net and done["drawdown"] == drawdown
            assert done["shares"] == done["pending_shares"] == 0
            assert pending["shares"] == pending["pending_shares"] == size
            assert pending["cash_minor"] == cash
            assert pending["reason"] == "SETTLEMENT_UNKNOWN"
            for key in ("settlement_minor", "net_minor", "equity_minor", "drawdown"):
                assert pending[key] is None
