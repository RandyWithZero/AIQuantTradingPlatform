"""Hand calculations for the fixed two-session stock tapes (local cents)."""

from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from backend.backtest.overnight import maximum, replay, report, schedule


@pytest.fixture(params=["US-S", "HK-S"])
def route(request):
    return request.param


@pytest.mark.parametrize("route,size,cash,common,exit_cash,held,peak,trough,loss", [
    ("US-S", 10, 898880, [999880, 1008880, 988880, 998880, 997880],
     1000760, [1000880, 1002880], "20:59:59", "13:30:00", 20000),
    ("HK-S", 100, 898900, [998900, 1008900, 983900, 998900, 998400],
     1002800, [1003900, 1006900], "07:59:59", "01:30:00", 25000),
])
def test_hand_calculation(route, size, cash, common, exit_cash, held, peak, trough, loss):
    tape = schedule(route)
    for hold in (False, True):
        result = replay(route, tape, benchmark=hold)
        points = result.points
        expected = [1000000, 1000000] + common + (held if hold else [exit_cash] * 2)
        assert [p.equity for p in points] == expected
        assert [p.cash for p in points] == [1000000] * 2 + [cash] * 5 + [cash if hold else exit_cash] * 2
        assert [p.shares for p in points] == [0] * 2 + [size] * 5 + [size if hold else 0] * 2
        assert [p.fees for p in points] == [0] * 2 + [100] * 5 + [100 if hold else 200] * 2
        assert [t.shares for t in result.trades] == ([size] if hold else [size, -size])
        assert [p.signal for p in points if p.signal is not None] == ([size] if hold else [size, 0])
        assert points[5].basis == (tape[5],)  # new day's warm-up
        assert points[6].basis == tape[5:7]
        worst = maximum(result.initial, points)
        assert result.drawdown == worst.rate == Decimal(loss) / common[1]
        assert worst.peak == datetime.fromisoformat(f"2026-03-06T{peak}.002Z")
        assert worst.trough == datetime.fromisoformat(f"2026-03-09T{trough}.002Z")
        assert result.profit == expected[-1] - 1000000


def test_hk_lunch_does_not_spend_the_pending_buy():
    tape = schedule("HK-S")
    good = replay("HK-S", tape)
    assert good.trades[0].at == datetime.fromisoformat("2026-03-06T05:00:01.002Z")
    for clock in ("04:00:00", "04:30:00", "04:59:59.999"):
        at = datetime.fromisoformat(f"2026-03-06T{clock}Z")
        stray = replace(tape[2], id="lunch", source=at, received=at, available=at, price=500)
        assert replay("HK-S", (*tape[:2], stray, *tape[2:])) == good
        no_reopen = replay("HK-S", (*tape[:2], stray, *tape[3:]))
        assert no_reopen.points[2].reason == "MISSING"
        assert not no_reopen.trades
        assert no_reopen.points[-1].fees == 0


@pytest.mark.parametrize("hold", [False, True])
def test_gap_is_unknown_and_does_not_rewrite_later_marks(route, hold):
    tape = schedule(route)
    full = replay(route, tape, benchmark=hold)
    # Exact cutoff is visible. Missing, delayed and stale prior-session
    # replacements cannot supply the second-day opening value.
    for substitute, reason in (
        ((), "MISSING"),
        ((replace(tape[4], available=tape[4].available + timedelta(milliseconds=1)),), "NOT_VISIBLE"),
        ((replace(tape[3], id=tape[4].id),), "WRONG_SLOT"),
    ):
        gap = replay(route, (*tape[:4], *substitute, *tape[5:]), benchmark=hold)
        previous, opening = gap.points[3:5]
        assert opening.reason == reason
        assert opening.equity is None and opening.source_hash is None
        assert (opening.cash, opening.shares, opening.fees) == (
            previous.cash, previous.shares, previous.fees)
        assert gap.points[:4] == full.points[:4]
        assert gap.points[5:] == full.points[5:]
        assert gap.profit == full.profit
        assert gap.drawdown is maximum(gap.initial, gap.points) is None
    terminal_gap = replay(route, tape[:-1], benchmark=hold)
    assert terminal_gap.points[-1].equity is terminal_gap.profit is terminal_gap.drawdown is None


def test_missing_exit_does_not_execute_on_later_mark(route):
    tape = schedule(route)
    result = replay(route, (*tape[:7], tape[8]))
    assert result.points[7].reason == "MISSING"
    assert len(result.trades) == 1
    assert result.points[8].shares == result.trades[0].shares
    assert result.points[8].fees == 100
    assert result.drawdown is None


def test_preclose_quote_cannot_be_replaced_by_a_settlement(route):
    tape = schedule(route)
    result = replay(route, (*tape[:3], replace(tape[3], kind="D"), *tape[4:]))
    assert len(result.points) == 9
    assert result.points[3].reason == "WRONG_SLOT"
    assert result.points[4].shares == result.points[2].shares
    assert result.worst is None


@pytest.mark.parametrize("hold", [False, True])
def test_no_future_price_leakage_across_the_weekend(route, hold):
    tape = schedule(route)
    original = replay(route, tape, benchmark=hold)
    assert replay(route, tape[::-1], benchmark=hold) == original
    for i in range(1, len(tape)):
        shocked = tuple(replace(e, price=e.price * 2) for e in tape[i:])
        for suffix in ((), shocked):
            other = replay(route, tape[:i] + suffix, benchmark=hold)
            assert other.points[:i] == original.points[:i]
    # A real change to Monday's second bar prevents the sale.
    raised = (*tape[:6], replace(tape[6], price=tape[5].price * 2), *tape[7:])
    changed = replay(route, raised, benchmark=hold)
    assert changed.points[:6] == original.points[:6]
    assert changed.trades == original.trades[:1]


def test_later_higher_high_cannot_precede_previous_low(route):
    tape = schedule(route)
    full = replay(route, tape, benchmark=True)
    later_high = replay(route, (*tape[:-1], replace(tape[-1], price=tape[-1].price * 2)),
                        benchmark=True)
    assert later_high.points[-1].equity > full.points[3].equity
    assert maximum(full.initial, full.points) == maximum(later_high.initial, later_high.points)


@pytest.mark.parametrize("route,profits", [
    ("US-S", [1000, 760, 520]),
    ("HK-S", [5000, 2800, 600]),
])
def test_costs_across_days(route, profits):
    assert [replay(route, schedule(route), cost=m).profit for m in (0, 1, 2)] == profits


def test_rendered_comparison(route, capsys):
    report(route)
    out = capsys.readouterr().out
    rate = "1.982396%" if route == "US-S" else "2.477946%"
    assert out.count(f"max_drawdown={rate} peak=2026-03-06T") == 2
    assert out.count("trough=2026-03-09T") == 2
    report(route, missing_open=True)
    gap = capsys.readouterr().out
    assert gap.count(" | NA | MISSING") == 2
    assert gap.count("max_drawdown=NA peak=NA trough=NA") == 2
