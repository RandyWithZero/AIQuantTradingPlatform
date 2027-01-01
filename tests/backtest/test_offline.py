"""Hand calculations for the isolated two-market replay."""

import json
from dataclasses import replace
from datetime import timedelta

import pytest

from backend.backtest import event_engine, offline
from backend.backtest.micro import SAMPLE_SHA256, replay, sample


@pytest.fixture
def config():
    return {"US-S": {"qty": 10, "min_move_bps": 0}, "HK-S": {"qty": 100, "min_move_bps": 0}}


def test_default_replay_is_deterministic_and_account_free(config, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("backtest touched external state")

    assert SAMPLE_SHA256 == "a876ffa091c40ae4b65671626c022a8359b2fee79f548aa0a496a29db8e4cfd2"
    expected = dict(mode="BACKTEST", engine=dict(name="bt", version="1.4.1"), config=config, metrics=[
        dict(strategy="trend-2-v1", route="US-S", currency="USD", buy_outcome="FILLED", net_minor=1760,
             initial_minor=1000000, trades=[
                 dict(side="BUY", qty=10, at="2026-03-06T14:32:01.002Z", price_minor=10102, fee_minor=100),
                 dict(side="SELL", qty=10, at="2026-03-06T14:33:01.002Z", price_minor=10298, fee_minor=100),
             ],
             drawdown_points=[
                 dict(at="2026-03-06T14:33:00.002Z", equity_minor=997880),
                 dict(at="2026-03-06T14:33:01.002Z", equity_minor=1001760),
             ],
             return_bps=18, fees_minor=200, max_drawdown_bps=21, closed_trades=1, win_rate_bps=10000),
        dict(strategy="trend-2-v1", route="HK-S", currency="HKD", buy_outcome="FILLED", net_minor=7800,
             initial_minor=1000000, trades=[
                 dict(side="BUY", qty=100, at="2026-01-05T05:00:01.002Z", price_minor=1010, fee_minor=100),
                 dict(side="SELL", qty=100, at="2026-01-05T05:01:01.002Z", price_minor=1090, fee_minor=100),
             ],
             drawdown_points=[
                 dict(at="2026-01-05T05:01:00.002Z", equity_minor=998400),
                 dict(at="2026-01-05T05:01:01.002Z", equity_minor=1007800),
             ],
             return_bps=78, fees_minor=200, max_drawdown_bps=16, closed_trades=1, win_rate_bps=10000),
    ])
    with monkeypatch.context() as guard:
        guard.setattr("sqlite3.connect", forbidden)
        guard.setattr("socket.socket.connect", forbidden)
        # Permit the locked libraries to read their own package data on import.
        event_engine._dependencies()
        guard.setattr("builtins.open", forbidden)
        result = offline.run(config)
    assert json.loads(json.dumps(result, allow_nan=False)) == expected
    for row in result["metrics"]:
        buy, sell = row["trades"]
        assert type(row["initial_minor"]) is int
        assert all(type(p["equity_minor"]) is int for p in row["drawdown_points"])
        assert all(type(t[k]) is int for t in row["trades"] for k in ("qty", "price_minor", "fee_minor"))
        assert buy["fee_minor"] + sell["fee_minor"] == row["fees_minor"]
        assert (sell["price_minor"] - buy["price_minor"]) * buy["qty"] - row["fees_minor"] == row["net_minor"]
    result["config"]["HK-S"]["qty"] = 1
    assert config["HK-S"]["qty"] == 100
    assert offline.run(config) == expected


@pytest.mark.parametrize("us,hk", [
    (None, None),
    (None, ("bt", "1.4.1")),
    (("bt", "1.4.1"), None),
    (("bt", "1.4.1"), ("bt", "1.4.0")),
    (("bt", "1.4.1"), ("other", "1.4.1")),
    (("other", "1.4.1"), ("other", "1.4.1")),
])
def test_unconfirmed_engine_keeps_legacy_report(config, monkeypatch, us, hk):
    books = {route: replay(route, sample(route)) for route in config}
    sources = {"US-S": us, "HK-S": hk}

    def simulate(route, events, **params):
        return replace(books[route], engine=sources[route])

    monkeypatch.setattr(offline, "simulate", simulate)
    monkeypatch.setattr(event_engine, "version", lambda name: pytest.fail("extra version lookup"))
    assert offline.run(config) == dict(mode="BACKTEST", config=config, metrics=[
        offline._metrics(route, book) for route, book in books.items()
    ])


def test_independent_sizes_and_fee_adjusted_loss(config):
    config["US-S"]["qty"] = 1
    config["HK-S"]["qty"] = 200
    us, hk = offline.run(config)["metrics"]
    # 196 cents gross minus two fees of 100. A losing closed sample, not null.
    assert (us["net_minor"], us["closed_trades"], us["win_rate_bps"]) == (-4, 1, 0)
    assert (hk["net_minor"], hk["return_bps"], hk["max_drawdown_bps"]) == (15800, 158, 31)
    assert hk["closed_trades"] == 1 and hk["win_rate_bps"] == 10000


def test_break_even_is_closed_but_not_profitable():
    events = sample("US-S")
    # Ten shares at 10102 and 10122 cover exactly the two 100-cent fees.
    result = replay("US-S", (*events[:-1], replace(events[-1], price=10124)), initial=200000)
    row = offline._metrics("US-S", result)
    assert row["initial_minor"] == 200000 and row["trades"][1]["price_minor"] == 10122
    assert (row["net_minor"], row["closed_trades"], row["win_rate_bps"]) == (0, 1, 0)


@pytest.mark.parametrize("route", ["US-S", "HK-S"])
@pytest.mark.parametrize("outcome", ["NOT_TRIGGERED", "CASH", "DEPTH"])
def test_no_entry_has_zero_cost_and_no_win_sample(route, outcome, config):
    if outcome == "NOT_TRIGGERED":
        config[route]["min_move_bps"] = 102
    elif outcome == "CASH":
        config[route]["qty"] = 100 if route == "US-S" else 1000
    else:
        config[route]["qty"] = 1100
    rows = {m["route"]: m for m in offline.run(config)["metrics"]}
    row = rows.pop(route)
    assert row["buy_outcome"] == outcome
    assert row["initial_minor"] == 1000000 and row["trades"] == []
    assert [p["equity_minor"] for p in row["drawdown_points"]] == [1000000, 1000000]
    assert row["win_rate_bps"] is None and row["closed_trades"] == 0
    assert row["net_minor"] == row["return_bps"] == row["fees_minor"] == row["max_drawdown_bps"] == 0
    other, = rows.values()
    assert (other["buy_outcome"], other["closed_trades"]) == ("FILLED", 1)


@pytest.mark.parametrize("route", ["US-S", "HK-S"])
def test_open_gain_and_unfilled_exit_are_not_wins(route):
    events = sample(route)
    benchmark = replay(route, events, benchmark=True)
    thin = replay(route, (*events[:-1], replace(events[-1], depth=0)))
    assert thin.points[-1].reason == "DEPTH"
    assert thin.points[-2].signal == 0
    for result in (thin, benchmark):
        row = offline._metrics(route, result)
        assert row["net_minor"] > 0 and row["fees_minor"] == 100
        assert row["closed_trades"] == 0 and row["win_rate_bps"] is None
    late = replace(events[-1], available=events[-1].available + timedelta(milliseconds=1))
    row = offline._metrics(route, replay(route, (*events[:-1], late)))
    assert row["net_minor"] is row["return_bps"] is row["max_drawdown_bps"] is None
    bar, quote = row["drawdown_points"]
    assert bar["equity_minor"] == (997880 if route == "US-S" else 998400)
    assert quote == dict(at="2026-03-06T14:33:01.002Z" if route == "US-S" else "2026-01-05T05:01:01.002Z",
                         equity_minor=None)
    assert row["fees_minor"] == 100 and row["win_rate_bps"] is None


@pytest.mark.parametrize("route,qty", [("US-S", 5), ("HK-S", 200)])
def test_threshold_boundary_and_future_perturbation(route, qty):
    events = sample(route)
    params = dict(qty=qty, min_move_bps=101)
    reference = replay(route, events, **params)
    assert [p.signal for p in reference.points] == [None, qty, None, 0, None]
    for i in range(1, len(events)):
        changed = events[:i] + tuple(replace(e, price=e.price * 2) for e in events[i:])
        assert replay(route, changed, **params).points[:i] == reference.points[:i]
    exact = (*events[:1], replace(events[1], price=events[0].price), *events[2:])
    assert replay(route, exact, min_move_bps=0).points[1].signal == 0


@pytest.mark.parametrize("change", [
    {"qty": None}, {"qty": True}, {"qty": 100.0}, {"qty": 101}, {"qty": 0},
    {"qty": 1_000_000_000}, {"min_move_bps": False}, {"min_move_bps": -1},
    {"min_move_bps": 10001}, {"price": 500}, {"account_id": "A"},
])
def test_bad_second_route_rejects_whole_request_before_replay(config, change, monkeypatch):
    monkeypatch.setattr(offline, "sample", lambda route: pytest.fail("premature replay"))
    config["HK-S"].update(change)
    with pytest.raises(ValueError, match="INVALID_BACKTEST_CONFIG"):
        offline.run(config)


def test_only_two_fixed_stock_routes(config):
    for invalid in (None, {}, [config], {"US-S": config["US-S"]},
                    dict(config, db="demo.sqlite3"), dict(config, **{"HK-C": {}}),
                    {"US-S": {"qty": 10}, "HK-S": config["HK-S"]}):
        with pytest.raises(ValueError, match="INVALID_BACKTEST_CONFIG"):
            offline.run(invalid)
