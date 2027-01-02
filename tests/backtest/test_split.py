"""Independent expectations for the fixed 2-for-1 stock tapes, in local cents."""

from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from backend.backtest.split import announcement, main, replay, tape, visible

MS = timedelta(milliseconds=1)


@pytest.fixture(params=["US-S", "HK-S"])
def route(request):
    return request.param


@pytest.fixture(params=[False, True], ids=["strategy", "hold"])
def hold(request):
    return request.param


@pytest.mark.parametrize("route,close,opening", [
    ("US-S", "2026-03-06T21:00:00Z", "2026-03-09T13:30:00Z"),
    ("HK-S", "2026-03-06T08:00:00Z", "2026-03-09T01:30:00Z"),
])
def test_announcement_and_effective_clocks(route, close, opening):
    n = announcement(route)
    start, end = datetime.fromisoformat(close), datetime.fromisoformat(opening)
    assert (n.announced, n.received, n.available, n.effective) == (start, start + MS, start + 2 * MS, end)
    assert visible(route, [n], start) is visible(route, [n], n.available - MS) is None
    assert visible(route, [n], n.available) == visible(route, [n], end - MS) == n
    events = tape(route)
    assert (events[4].source, events[4].received, events[4].available) == (end, end, end)
    result = replay(route, events, [n])
    assert [p.notice for p in result.points] == [None] * 3 + [n] * 5
    assert [p.at for p in result.points if p.adjusted_now] == [end]


@pytest.mark.parametrize("route,size,old,entry,cash,exit_price,held,flat", [
    ("US-S", 10, 10000, 10002, 899880, 4998, 999880, 999740),
    ("HK-S", 100, 1000, 1010, 898900, 490, 998900, 996800),
])
def test_split_preserves_value_and_open_cost(route, size, old, entry, cash, exit_price, held, flat, hold):
    events = tape(route)
    notice = announcement(route)
    result = replay(route, events, [notice], benchmark=hold)
    assert replay(route, events[::-1], [notice] * 3, benchmark=hold) == result
    points = result.points
    assert [p.signal for p in points] == [None, size, None, None, None, None if hold else 0, None, None]
    buy, before, after, decision, sale, last = points[2:]
    assert (buy.trade.shares, buy.trade.price, buy.trade.fee) == (size, entry, 100)
    assert before.research == (old,)
    assert after.research == (old // 2,)
    assert decision.research == (old // 2, old // 2)
    assert decision.basis == (events[3], events[5])
    assert decision.basis[0].price == old  # the raw Friday bar remains immutable
    assert before.shares == size and after.shares == decision.shares == 2 * size
    assert before.raw * before.shares == after.raw * after.shares == 100000
    assert before.carrying_cost == after.carrying_cost == size * entry
    assert before.unit_cost == 2 * after.unit_cost == entry
    for p in (buy, before, after, decision):
        assert (p.cash, p.equity, p.fees) == (cash, held, 100)
    assert [p.adjusted_now for p in points] == [False] * 4 + [True] + [False] * 3
    assert sale.raw == old // 2
    if hold:
        assert result.trades == [buy.trade]
        assert (last.cash, last.shares, last.fees, last.carrying_cost) == (cash, 2 * size, 100, size * entry)
    else:
        assert result.trades == [buy.trade, sale.trade]
        assert (sale.trade.shares, sale.trade.price, sale.trade.fee) == (-2 * size, exit_price, 100)
        assert (last.cash, last.shares, last.fees, last.carrying_cost) == (flat, 0, 200, 0)
    end = held if hold else flat
    assert result.profit == end - 1000000
    assert result.drawdown == Decimal(1000000 - end) / 1000000
    value = size * entry + (0 if hold else 2 * size * exit_price)
    assert result.turnover == Decimal(value) / 1000000
    for cost in (0, 2):
        trial = replay(route, events, [notice], benchmark=hold, cost=cost)
        assert trial.profit == cost * result.profit
        if not cost:
            assert all(p.equity == 1000000 for p in trial.points)


def test_exact_and_late_notice_never_rewrite_history(route, hold):
    events = tape(route)
    n = announcement(route)
    normal = replay(route, events, [n], benchmark=hold)
    missing = replay(route, events, [], benchmark=hold)
    exact = replay(route, events, [replace(n, available=n.effective)], benchmark=hold)
    late = replay(route, events, [replace(n, available=n.effective + MS)], benchmark=hold)
    assert normal.points[:3] == missing.points[:3]
    assert normal.points[3].source_hash != missing.points[3].source_hash
    assert exact.points[:4] == late.points[:4] == missing.points[:4]
    assert exact.points[4].adjusted_now and exact.points[4].equity == normal.points[4].equity
    assert late.points[4] == missing.points[4]
    assert late.points[4].shares == normal.points[3].shares
    assert late.points[4].reason == "SPLIT_UNCONFIRMED"
    assert late.points[4].equity is late.points[4].source_hash is late.drawdown is None
    assert late.points[5].adjusted_now and late.points[5].research == normal.points[5].research
    assert late.trades == normal.trades and late.profit == normal.profit
    assert missing.profit is None and len(missing.trades) == 1
    assert all(p.signal is None and p.fees == 100 for p in missing.points[4:])


def test_entitlement_does_not_depend_on_opening_mark_or_unfilled_target(route, hold):
    events = tape(route)
    notices = [announcement(route)]
    gap = replay(route, (*events[:4], *events[5:]), notices, benchmark=hold)
    opening = gap.points[4]
    assert opening.reason == "MISSING" and opening.equity is None
    assert opening.adjusted_now and opening.shares == 2 * gap.points[3].shares
    assert gap.points[5].shares == opening.shares and not gap.points[5].adjusted_now
    unfilled = replay(route, (*events[:2], *events[3:]), notices, benchmark=hold)
    assert unfilled.points[1].signal and not unfilled.trades
    assert all((p.shares, p.carrying_cost, p.fees, p.cash) == (0, 0, 0, 1000000)
               for p in unfilled.points)


def test_adjusted_window_changes_signal_but_not_old_fill(route):
    events = tape(route)
    n = announcement(route)
    original = replay(route, events, [n])
    # Rising by one post-split tick is still below the unadjusted Friday close.
    raised = replace(events[5], price=events[5].price + (1 if route == "US-S" else 5))
    changed = replay(route, (*events[:5], raised, *events[6:]), [n])
    assert changed.points[:5] == original.points[:5]
    assert changed.points[5].research[0] < raised.price < events[3].price
    assert changed.points[5].signal is None and changed.trades == original.trades[:1]
    assert changed.points[5].source_hash != original.points[5].source_hash
    assert changed.points[-1].shares == 2 * original.trades[0].shares


def test_future_quotes_do_not_reprice_history(route, hold):
    events = tape(route)
    notices = [announcement(route)]
    baseline = replay(route, events, notices, benchmark=hold)
    for i in range(1, len(events)):
        for tail in ((), tuple(replace(e, price=2 * e.price) for e in events[i:])):
            trial = replay(route, events[:i] + tail, notices, benchmark=hold)
            assert trial.points[:i] == baseline.points[:i]


def test_execution_tracks_the_raw_quote_not_the_research_bar(route):
    events = tape(route)
    tick = 1 if route == "US-S" else 5
    higher = replace(events[6], price=events[6].price + tick)
    notices = [announcement(route)]
    reference = replay(route, events, notices)
    trial = replay(route, (*events[:6], higher, events[7]), notices)
    assert trial.points[:6] == reference.points[:6]
    assert trial.points[6].research == reference.points[6].research
    assert trial.trades[1].price == higher.price - 2 * tick
    assert trial.profit - reference.profit == -trial.trades[1].shares * tick


def test_late_raw_exit_does_not_sell_on_next_mark(route):
    events = tape(route)
    late = replace(events[6], available=events[6].available + MS)
    result = replay(route, (*events[:6], late, events[7]), [announcement(route)])
    assert result.points[6].reason == "NOT_VISIBLE"
    assert result.points[6].equity is result.drawdown is None
    assert len(result.trades) == 1
    assert result.points[-1].shares == 2 * result.trades[0].shares
    assert result.points[-1].fees == 100


def test_notice_identity_and_terms(route):
    n = announcement(route)
    other = announcement("HK-S" if route == "US-S" else "US-S")
    assert replay(route, tape(route), [other, n]) == replay(route, tape(route), [n])
    conflict = replace(n, available=n.effective)
    assert visible(route, [n, conflict], n.available) == n
    with pytest.raises(ValueError, match="conflicting"):
        replay(route, tape(route), [n, conflict])
    for bad in (replace(n, received=n.announced - MS), replace(n, factor=3),
                replace(n, effective=n.effective + MS)):
        with pytest.raises(ValueError, match="invalid|does not match"):
            replay(route, tape(route), [bad])


def test_report(capsys):
    main()
    output = capsys.readouterr().out
    assert output.count(" | True | ") == 4
    assert "fills=2 net=-2.60 turnover=19.998% max_drawdown=0.026%" in output
    assert "fills=2 net=-32.00 turnover=19.900% max_drawdown=0.320%" in output
    assert "fills=1 net=-1.20 turnover=10.002% max_drawdown=0.012%" in output
    assert "fills=1 net=-11.00 turnover=10.100% max_drawdown=0.110%" in output
