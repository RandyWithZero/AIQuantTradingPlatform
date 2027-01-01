"""Compare the bt-driven portfolio to the frozen stock oracle, including every fill."""

import sys
from dataclasses import replace
from datetime import timedelta

import pytest

from backend.backtest import event_engine, micro, offline


def settings():
    return {route: dict(qty=market.size, min_move_bps=0) for route, market in micro.MARKETS.items()}


def compare(route, tape, **changes):
    params = {**settings()[route], **changes}
    reference = micro.replay(route, tape, **params)
    actual = event_engine.simulate(route, tape, **params)
    assert actual.trades == reference.trades
    assert actual.points == reference.points
    assert actual.turnover == reference.turnover
    assert offline._metrics(route, actual) == offline._metrics(route, reference)
    return actual


@pytest.mark.parametrize("route", ["US-S", "HK-S"])
@pytest.mark.parametrize("cost", [0, 1, 2])
@pytest.mark.parametrize("benchmark", [False, True])
def test_round_trip_and_hold(route, cost, benchmark):
    tape = micro.sample(route)
    result = compare(route, tape, cost=cost, benchmark=benchmark)
    assert len(result.trades) == (1 if benchmark else 2)
    details = offline._metrics(route, result)["trades"]
    assert [t["fee_minor"] for t in details] == [t.fee for t in result.trades]
    assert result.trades[0].at == tape[2].available
    assert result.trades[0].at - tape[1].available == timedelta(seconds=3601 if route == "HK-S" else 1)
    assert all(type(n) is int for t in result.trades for n in
               (t.shares, t.price, t.fee, t.spread, t.slippage, t.cash))


@pytest.mark.parametrize("route", ["US-S", "HK-S"])
def test_threshold_prefixes_and_rejections(route):
    tape = micro.sample(route)
    ref = compare(route, tape, min_move_bps=101)
    assert len(ref.trades) == 2
    skipped = compare(route, tape, min_move_bps=102)
    assert not skipped.trades
    assert offline._metrics(route, skipped)["buy_outcome"] == "NOT_TRIGGERED"
    for n in range(1, len(tape)):
        for suffix in ((), tuple(replace(e, price=e.price * 2) for e in tape[n:])):
            trial = compare(route, tape[:n] + suffix, min_move_bps=101)
            assert trial.points[:n] == ref.points[:n]
            if not suffix:
                # One bar cannot decide. Two bars triggered a buy but lack its quote.
                expected = "UNFILLED" if n == 1 else "MISSING" if n == 2 else "FILLED"
                assert offline._metrics(route, trial)["buy_outcome"] == expected
    for qty, reason in ((1000, "CASH"), (1100, "DEPTH")):
        trial = compare(route, tape, qty=qty)
        assert not trial.trades and trial.points[2].reason == reason
        assert all((p.cash, p.shares) == (micro.INITIAL, 0) for p in trial.points)


@pytest.mark.parametrize("route,qty,mid", [("US-S", 100, 9998), ("HK-S", 1000, 990)])
def test_buy_needs_cash_for_fee_as_well_as_principal(route, qty, mid):
    tape = list(micro.sample(route))
    tick = micro.MARKETS[route].tick
    tape[2] = replace(tape[2], price=mid)
    assert (mid + 2 * tick) * qty == micro.INITIAL
    rejected = compare(route, tape, qty=qty)
    assert rejected.points[2].reason == "CASH" and not rejected.trades
    assert all((p.cash, p.shares) == (micro.INITIAL, 0) for p in rejected.points)
    assert offline._metrics(route, rejected)["fees_minor"] == 0

    # One tick lower covers the fee exactly in USD, with HKD 49 left in HK.
    tape[2] = replace(tape[2], price=mid - tick)
    bought = compare(route, tape, qty=qty).trades[0]
    assert (bought.shares, bought.fee, bought.cash) == (qty, 100, qty * tick - 100)


@pytest.mark.parametrize("route", ["US-S", "HK-S"])
@pytest.mark.parametrize("i", [2, 4])
def test_only_one_opportunity(route, i):
    tape = micro.sample(route)
    q = tape[i]
    for replacement, reason in (
        ((), "MISSING"),
        ((replace(q, depth=0),), "DEPTH"),
        ((replace(q, available=q.available + timedelta(milliseconds=1)),), "NOT_VISIBLE"),
        ((replace(q, source=tape[i - 1].available),), "WRONG_SLOT"),
    ):
        result = compare(route, tape[:i] + replacement + tape[i + 1:])
        assert result.points[i].reason == reason
        assert (result.points[i].equity is None) == (reason != "DEPTH")
        assert len(result.trades) == (0 if i == 2 else 1)
        row = offline._metrics(route, result)
        assert row["win_rate_bps"] is None
        assert row["buy_outcome"] == (reason if i == 2 else "FILLED")
        if i == 2:
            assert row["trades"] == []
            # A missing buy quote is outside the three-point drawdown grid.
            assert row["max_drawdown_bps"] == 0
        else:
            assert (row["drawdown_points"][-1]["equity_minor"] is None) == (reason != "DEPTH")
            assert (row["max_drawdown_bps"] is None) == (reason != "DEPTH")
            buy, = row["trades"]
            assert buy == dict(side="BUY", qty=micro.MARKETS[route].size,
                               at=tape[2].available.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                               price_minor=10102 if route == "US-S" else 1010, fee_minor=100)
            assert row["closed_trades"] == 0 and row["fees_minor"] == 100


@pytest.mark.parametrize("route,bar_at,net", [
    ("US-S", "2026-03-06T14:33:00.002Z", 1880),
    ("HK-S", "2026-01-05T05:01:00.002Z", 8900),
])
def test_missing_last_bar_preserves_terminal_mark(route, bar_at, net):
    tape = micro.sample(route)
    result = compare(route, tape[:3] + tape[4:])
    row = offline._metrics(route, result)
    bar, quote = row["drawdown_points"]
    assert bar == dict(at=bar_at, equity_minor=None)
    assert result.drawdown is row["max_drawdown_bps"] is None
    assert quote["equity_minor"] == micro.INITIAL + net
    assert row["net_minor"] == net


@pytest.mark.parametrize("route", ["US-S", "HK-S"])
@pytest.mark.parametrize("price", [None, 0, 500])
def test_terminal_distribution(route, price):
    tape = list(micro.sample(route))
    tape[3] = replace(tape[3], kind="D", price=price)
    result = compare(route, tape)
    assert len(result.points) == 4 and len(result.trades) == 1


def test_offline_uses_two_real_bt_books(monkeypatch):
    bt, _, _ = event_engine._dependencies()
    original = bt.Backtest.run
    books = []
    version = event_engine.version
    checks = []

    def checked_version(name):
        checks.append(name)
        return version(name)

    def record(trial):
        original(trial)
        books.append(trial.strategy)

    monkeypatch.setattr(event_engine, "version", checked_version)
    monkeypatch.setattr(bt.Backtest, "run", record)
    monkeypatch.setattr(micro, "replay", lambda *a, **kw: pytest.fail("oracle in production"))
    monkeypatch.setattr(micro, "estimate", lambda *a, **kw: pytest.fail("legacy execution"))
    report = offline.run(settings())
    assert checks == ["bt", "ffn", "bt", "ffn"]
    assert report["engine"] == {"name": "bt", "version": "1.4.1"}
    assert len(books) == 2
    assert [list(book.children) for book in books] == [["US-S"], ["HK-S"]]
    for book, row, route, net in zip(books, report["metrics"], micro.MARKETS, (1760, 7800), strict=True):
        tape = micro.sample(route)
        assert list(book.cash.index[1:]) == [e.available for e in tape]
        size = micro.MARKETS[route].size
        assert list(book.children[route].positions.iloc[1:]) == [0, 0, size, size, 0]
        assert list(book.fees.iloc[1:]) == [0, 0, 100, 0, 100]
        assert book.capital == book.value == micro.INITIAL + net
        assert row["initial_minor"] == book.cash.iloc[0]
        assert [p["equity_minor"] for p in row["drawdown_points"]] == [
            p.equity for p in book.perm["points"][-2:]
        ]
        assert [t["price_minor"] for t in row["trades"]] == [
            p.trade.price for p in book.perm["points"] if p.trade
        ]
        assert row["net_minor"] == net


@pytest.mark.parametrize("attribute,value", [
    ("__name__", "other"), ("__version__", "1.4.0"), ("__version__", None),
])
def test_second_module_conflict_omits_engine(monkeypatch, attribute, value):
    from types import SimpleNamespace

    bt, pd, checked = event_engine._dependencies()
    second = SimpleNamespace(**vars(bt))
    setattr(second, attribute, value)
    loads = iter([(bt, pd, checked), (second, pd, checked)])
    monkeypatch.setattr(event_engine, "_dependencies", lambda: next(loads))
    report = offline.run(settings())
    assert "engine" not in report
    assert [row["net_minor"] for row in report["metrics"]] == [1760, 7800]


@pytest.mark.parametrize("fault, failure", [
    ("commission", event_engine.ReconciliationFailed),
    ("skipped", event_engine.ReconciliationFailed),
    ("late-import", event_engine.DependencyUnavailable),
])
def test_second_book_failure_rejects_entire_report(monkeypatch, fault, failure):
    bt, _, _ = event_engine._dependencies()
    original = bt.Backtest.run

    def disrupt(trial):
        if "HK-S" in trial.data.columns:
            if fault == "skipped":
                return
            if fault == "late-import":
                raise ImportError("unavailable")
            trial.strategy.set_commissions(lambda q, p: 101)
        original(trial)

    monkeypatch.setattr(bt.Backtest, "run", disrupt)
    with pytest.raises(failure):
        offline.run(settings())


@pytest.mark.parametrize("fault", ["missing", "wrong-version"])
def test_no_fallback(monkeypatch, fault):
    monkeypatch.setattr(event_engine, "version", lambda name: "1.4.1" if fault == "missing" else "1.4.0")
    if fault == "missing":
        monkeypatch.setitem(sys.modules, "bt", None)
    with pytest.raises(event_engine.DependencyUnavailable, match="BACKTEST_ENGINE_UNAVAILABLE"):
        offline.run(settings())
    bad = settings()
    bad["HK-S"]["qty"] = 101
    with pytest.raises(ValueError, match="INVALID_BACKTEST_CONFIG"):
        offline.run(bad)
