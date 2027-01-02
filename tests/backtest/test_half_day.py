"""Synthetic March 10 equity early close. Independent UTC and cent expectations."""

from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest

from backend.backtest import micro
from backend.backtest.half_day import main, quote_check, replay, tape

MS = timedelta(milliseconds=1)


@pytest.fixture(params=["US-S", "HK-S"])
def route(request):
    return request.param


@pytest.fixture(params=[False, True], ids=["strategy", "hold"])
def hold(request):
    return request.param


@pytest.mark.parametrize("route,clock,qty,price,cash,mark,end,profits", [
    ("US-S", "16:59:59.999", 10, 10102, 898880, 999880, 1001880, [2000, 1880, 1760]),
    ("HK-S", "03:59:59.999", 100, 1010, 898900, 998900, 1008900, [10000, 8900, 7800]),
])
def test_last_millisecond(route, clock, qty, price, cash, mark, end, profits, hold):
    events = tape(route, "before")
    result = replay(route, "before", events, benchmark=hold)
    a, b, buy, later = result.points
    assert [p.signal for p in result.points] == [None, qty, None, None]
    assert b.basis == events[:2]
    assert a.equity == b.equity == 1000000
    assert buy.at == events[2].source == datetime.fromisoformat(f"2026-03-10T{clock}Z")
    assert result.trades == [buy.trade]
    assert (buy.trade.at, buy.trade.price, buy.trade.shares) == (buy.at, price, qty)
    assert (buy.equity, later.equity) == (mark, end)
    for p in (buy, later):
        assert (p.cash, p.shares, p.fees) == (cash, qty, 100)
        assert p.reason is None and p.source_hash
    assert result.turnover == Decimal(qty * price) / 1000000
    assert result.drawdown == Decimal(1000000 - mark) / 1000000
    assert [replay(route, "before", events, benchmark=hold, cost=m).profit
            for m in (0, 1, 2)] == profits


def assert_no_buy(result):
    assert result.points[1].signal in (10, 100)
    assert not result.trades and result.profit == 0
    assert all((p.shares, p.fees, p.cash) == (0, 0, 1000000) for p in result.points)
    later = result.points[-1]
    assert later.reason is None and later.source_hash
    assert later.signal is None and later.equity == 1000000


@pytest.mark.parametrize("case,source_delta,cutoff_delta", [
    ("at", -1, 0), ("after", -1, 1), ("new-at", 0, 0), ("new-after", 1, 1),
])
def test_closed_before_estimation(route, hold, case, source_delta, cutoff_delta):
    before = tape(route, "before")
    control = replay(route, "before", before, benchmark=hold)
    close = control.points[2].at + MS
    events = tape(route, case)
    if source_delta == -1:
        assert events == before
    assert events[2].source == close + source_delta * MS
    with patch.object(micro, "estimate", wraps=micro.estimate) as estimate:
        result = replay(route, case, events, benchmark=hold)
        estimate.assert_not_called()
    assert result.points[:2] == control.points[:2]
    rejected = result.points[2]
    assert rejected.at == close + cutoff_delta * MS
    assert rejected.reason == "SESSION_CLOSED"
    assert rejected.equity is rejected.source_hash is result.worst is None
    assert_no_buy(result)


def test_hk_does_not_reopen_in_afternoon(hold):
    events = tape("HK-S", "afternoon")
    result = replay("HK-S", "afternoon", events, benchmark=hold)
    assert result.points[2].at == datetime.fromisoformat("2026-03-10T05:00:00Z")
    assert result.points[2].reason == "SESSION_CLOSED"
    assert_no_buy(result)


def test_pending_signal_expires_without_intervening_quote(route, hold):
    events = tape(route, "no-slot")
    assert [e.kind for e in events] == ["B", "B", "Q"]
    assert events[1].source.day == 10 and events[2].source.day == 20
    with patch.object(micro, "estimate", wraps=micro.estimate) as estimate:
        result = replay(route, "no-slot", events, benchmark=hold)
        estimate.assert_not_called()
    assert_no_buy(result)
    assert result.drawdown == 0


def test_unfilled_quote_does_not_roll(route, hold):
    a, b, q, later = tape(route, "before")
    for events, reason in (
        ((a, b, later), "MISSING"),
        ((a, b, replace(q, available=q.available + MS), later), "NOT_VISIBLE"),
        ((a, b, replace(q, depth=micro.MARKETS[route].size - 1), later), "DEPTH"),
        ((a, b, replace(q, suspended=True), later), "SUSPENDED"),
    ):
        result = replay(route, "before", events, benchmark=hold)
        assert_no_buy(result)
        point = result.points[2]
        assert point.reason == reason
        if reason == "DEPTH":
            assert point.equity == 1000000 and point.source_hash and result.drawdown == 0
        else:
            assert point.equity is point.source_hash is result.drawdown is None


def test_calendar_evidence_and_age(route):
    q = tape(route, "before")[2]
    for day, reason in ((11, "SESSION_CLOSED"), (12, "CALENDAR_UNKNOWN")):
        at = q.source.replace(day=day, hour=15 if route == "US-S" else 3,
                              minute=0, second=0, microsecond=0)
        assert quote_check(route, replace(q, source=at, received=at, available=at), at) == reason
    for age, reason in ((4999, None), (5000, "QUOTE_STALE")):
        assert quote_check(route, replace(q, source=q.source - age * MS), q.source) == reason


def test_suffix_changes_cannot_rewrite_prior_points(route, hold):
    events = tape(route, "before")
    first = replay(route, "before", events, benchmark=hold)
    for n in range(1, len(events)):
        for suffix in ((), tuple(replace(e, price=e.price * 2) for e in events[n:])):
            trial = replay(route, "before", events[:n] + suffix, benchmark=hold)
            assert trial.points[:n] == first.points[:n]


def test_report(capsys):
    main()
    output = capsys.readouterr().out
    assert output.count("fills=1 net=18.80 turnover=10.102% max_drawdown=0.012%") == 2
    assert output.count("fills=1 net=89.00 turnover=10.100% max_drawdown=0.110%") == 2
    assert output.count("NA | SESSION_CLOSED") == 18
    assert output.count("fills=0 net=0.00 turnover=0.000% max_drawdown=0.000%") == 4
