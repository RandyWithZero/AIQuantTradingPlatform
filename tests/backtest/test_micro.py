"""Independent hand calculations for the micro-129-v1 synthetic example."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from backend.backtest.__main__ import main
from backend.backtest.micro import SAMPLE_SHA256, replay, sample, verify_prefixes


def test_report(capsys):
    assert SAMPLE_SHA256 == "a876ffa091c40ae4b65671626c022a8359b2fee79f548aa0a496a29db8e4cfd2"
    main()
    first = capsys.readouterr().out
    main()
    assert capsys.readouterr().out == first
    assert "U2->U3 +10 @ 101.02" in first
    assert "net=17.60 (0.176%) max_drawdown=0.212%" in first
    assert "H4->H5 -100 @ 10.90" in first
    assert "net=78.00 (0.780%) max_drawdown=0.160%" in first
    assert first.count("prefix checks OK") == 2


@pytest.mark.parametrize("route,size,prices,balances,low,profit,hold,dd,turnover", [
    ("US-S", 10, [10102, 10298], [898880, 1001760], 997880, 1760, 1880, "0.00212", "0.204"),
    ("HK-S", 100, [1010, 1090], [898900, 1007800], 998400, 7800, 8900, "0.0016", "0.21"),
])
def test_round_trip(route, size, prices, balances, low, profit, hold, dd, turnover):
    events = sample(route)
    result = replay(route, events)
    assert [p.signal for p in result.points] == [None, size, None, 0, None]
    assert [t.shares for t in result.trades] == [size, -size]
    assert [t.price for t in result.trades] == prices
    assert [t.cash for t in result.trades] == balances
    assert [t.fee for t in result.trades] == [100, 100]
    assert result.points[3].equity == low
    assert result.profit == profit
    assert result.drawdown == Decimal(dd)
    assert result.turnover == Decimal(turnover)
    benchmark = replay(route, events, benchmark=True)
    assert benchmark.trades == result.trades[:1]
    assert benchmark.profit == hold
    assert benchmark.points[-1].shares == size


@pytest.mark.parametrize("route", ["US-S", "HK-S"])
def test_future_prices_and_truncation(route):
    events = sample(route)
    original = replay(route, events)
    verify_prefixes(route, events, original)
    # Vary one future price at a time, including the execution quote.
    for i in range(1, len(events)):
        copy = list(events)
        copy[i] = replace(copy[i], price=copy[i].price * 2)
        assert replay(route, copy).points[:i] == original.points[:i]
        assert replay(route, events[:i]).points[:i] == original.points[:i]
    assert replay(route, events[::-1]) == original


def test_f1_changes_the_suffix_without_rewriting_the_buy():
    original = sample("US-S")
    altered = (*original[:3], replace(original[3], price=11000), replace(original[4], price=8000))
    before, after = replay("US-S", original), replay("US-S", altered)
    assert after.points[:3] == before.points[:3]
    assert after.points[3].signal is None
    assert after.trades == before.trades[:1]
    assert after.points[-1].shares == 10
    assert after.profit == -21120


@pytest.mark.parametrize("problem,reason", [
    ("available", "NOT_VISIBLE"), ("closed", "NOT_CLOSED"), ("received", "CLOCK_UNTRUSTED"),
])
def test_fixed_decision_time(problem, reason):
    a, b, q, *rest = sample("US-S")
    later = b.available + timedelta(milliseconds=1)
    changed = replace(b, **{problem: False if problem == "closed" else later})
    result = replay("US-S", (a, changed, q, *rest))
    assert result.points[1].reason == reason
    assert all(p.signal is None for p in result.points)
    assert not result.trades


@pytest.mark.parametrize("changes,initial,reason", [
    ({"depth": 9}, 1000000, "DEPTH"),
    ({"suspended": True}, 1000000, "SUSPENDED"),
    ({}, 100000, "CASH"),
])
def test_no_fill_no_cost_no_late_retry(changes, initial, reason):
    a, b, q, *rest = sample("US-S")
    result = replay("US-S", (a, b, replace(q, **changes), *rest), initial=initial)
    assert result.points[2].reason == reason
    assert not result.trades
    assert result.profit == result.turnover == 0


def test_lunch_and_missing_final_mark():
    events = sample("HK-S")
    assert replay("HK-S", events).trades[0].at.isoformat() == "2026-01-05T05:00:01.002000+00:00"
    q = events[2]
    lunch = q.source - timedelta(minutes=30)
    bad = replace(q, source=lunch, received=lunch, available=lunch)
    result = replay("HK-S", (*events[:2], bad, *events[3:]))
    assert result.points[2].reason == "WRONG_SLOT"
    assert not result.trades
    for benchmark in (True, False):
        short = replay("HK-S", events[:-1], benchmark=benchmark)
        assert short.points[-1].reason == "MISSING"
        assert short.profit is short.drawdown is None


def test_cost_sensitivity():
    results = [replay("US-S", sample("US-S"), cost=m) for m in (0, 1, 2)]
    assert [r.profit for r in results] == [2000, 1760, 1520]
    assert sum(t.spread for t in results[1].trades) == 20
    assert sum(t.slippage for t in results[1].trades) == 20


@pytest.mark.parametrize("benchmark", [False, True])
def test_delisting_is_not_dropped(benchmark):
    events = sample("US-S")
    for payout, pnl, shares in ((8000, -21120, 0), (None, None, 10)):
        changed = (*events[:3], replace(events[3], kind="D", price=payout), events[4])
        result = replay("US-S", changed, benchmark=benchmark)
        assert result.points[:3] == replay("US-S", events, benchmark=benchmark).points[:3]
        assert result.points[-1].event == "U4"
        assert result.points[-1].shares == shares
        assert result.profit == pnl
