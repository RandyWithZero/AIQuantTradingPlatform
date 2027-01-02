"""Hand calculations for the two overnight-v1 books, with no currency conversion."""

from dataclasses import replace
from datetime import timedelta

import pytest

from backend.backtest.overnight import replay, schedule
from backend.backtest.overnight_costs import main, summary


@pytest.fixture(params=["US-S", "HK-S"])
def route(request):
    return request.param


@pytest.fixture(params=[0, 1, 2])
def cost(request):
    return request.param


def test_report(capsys):
    main()
    intro, header, *rows = capsys.readouterr().out.splitlines()
    assert "overnight-v1" in intro and "initial=10000.00" in intro
    assert header.split(" | ") == [
        "currency", "book", "cost", "fills", "buy", "sell", "total", "turnover",
        "half-spread", "slippage", "fees", "net",
    ]
    # USD 10 shares at raw 101 / 102, last 104. HKD 100 at 10 / 10.50, last 10.80.
    assert [row.replace(" | ", " ") for row in rows] == [
        "USD strategy 0x 2 1010.00 1020.00 2030.00 20.300% 0.00 0.00 0.00 10.00",
        "USD strategy 1x 2 1010.20 1019.80 2030.00 20.300% 0.20 0.20 2.00 7.60",
        "USD strategy 2x 2 1010.40 1019.60 2030.00 20.300% 0.40 0.40 4.00 5.20",
        "USD hold 0x 1 1010.00 0.00 1010.00 10.100% 0.00 0.00 0.00 30.00",
        "USD hold 1x 1 1010.20 0.00 1010.20 10.102% 0.10 0.10 1.00 28.80",
        "USD hold 2x 1 1010.40 0.00 1010.40 10.104% 0.20 0.20 2.00 27.60",
        "HKD strategy 0x 2 1000.00 1050.00 2050.00 20.500% 0.00 0.00 0.00 50.00",
        "HKD strategy 1x 2 1010.00 1040.00 2050.00 20.500% 10.00 10.00 2.00 28.00",
        "HKD strategy 2x 2 1020.00 1030.00 2050.00 20.500% 20.00 20.00 4.00 6.00",
        "HKD hold 0x 1 1000.00 0.00 1000.00 10.000% 0.00 0.00 0.00 80.00",
        "HKD hold 1x 1 1010.00 0.00 1010.00 10.100% 5.00 5.00 1.00 69.00",
        "HKD hold 2x 1 1020.00 0.00 1020.00 10.200% 10.00 10.00 2.00 58.00",
    ]


@pytest.mark.parametrize("hold", [False, True])
def test_costs_charged_once(route, cost, hold):
    events = schedule(route)
    result = replay(route, events, benchmark=hold, cost=cost)
    tick = 1 if route == "US-S" else 5
    cash, shares, fees, amount = 1000000, 0, 0, 0
    for event, point in zip(events, result.points, strict=True):
        trade = point.trade
        if trade:
            impact = abs(trade.shares) * tick * cost
            assert (trade.spread, trade.slippage, trade.fee) == (impact, impact, 100 * cost)
            # Reconcile from raw midpoint separately from booked execution price.
            cash -= trade.shares * event.price + 2 * impact + 100 * cost
            assert cash == trade.cash
            shares += trade.shares
            fees += 100 * cost
            amount += abs(trade.shares) * trade.price
        assert (point.cash, point.shares, point.fees) == (cash, shares, fees)
    assert result.turnover * 1000000 == amount
    assert result.profit == cash + shares * events[-1].price - 1000000


@pytest.mark.parametrize("hold", [False, True])
def test_unfilled_buy_has_no_turnover_or_cost(route, cost, hold):
    events = schedule(route)
    shallow = replace(events[2], depth=0)
    result = replay(route, (*events[:2], shallow, *events[3:]), benchmark=hold, cost=cost)
    assert result.points[1].signal and result.points[2].reason == "DEPTH"
    assert summary(result) == (0, "0.00", "0.00", "0.00", "0.000%", "0.00", "0.00", "0.00", "0.00")


def test_rejected_sale_keeps_only_buy_and_final_mark_is_not_a_fill(route, cost):
    events = schedule(route)
    held = replay(route, events, benchmark=True, cost=cost)
    late = replace(events[7], available=events[7].available + timedelta(milliseconds=1))
    for quotes, reason in (((), "MISSING"), ((late,), "NOT_VISIBLE")):
        result = replay(route, (*events[:7], *quotes, events[8]), cost=cost)
        assert result.points[6].signal == 0 and result.points[7].reason == reason
        assert result.trades == held.trades
        assert summary(result) == summary(held)


def test_missing_final_mark_keeps_traded_amounts(route, cost):
    events = schedule(route)
    full = replay(route, events, benchmark=True, cost=cost)
    gap = replay(route, events[:-1], benchmark=True, cost=cost)
    assert summary(gap) == (*summary(full)[:-1], "NA")
