"""Compare an isolated demo replay to a fresh personal simulator with identical inputs."""

from contextlib import closing
from dataclasses import replace

import pytest

from backend.backtest import personal, strategy_replay
from backend.personal import broker, engine
from backend.risk.markets.gate import MarketGate


@pytest.fixture(params=["US-S", "HK-S"])
def market(request):
    if request.param == "US-S":
        return "US-S", "USD", 10, 990, "2026-03-09T13:30", (1000, 1020, 990, 950, 940)
    return "HK-S", "HKD", 200, 1980, "2026-03-09T05:00", (2000, 2040, 1980, 1900, 1880)


@pytest.mark.parametrize("case,outcome,last,end", [
    ("exact", "FILLED", 3, "STOP_LOSS"),
    ("hold_only", "HOLD", 4, "COMPLETE"),
    ("threshold", "HOLD", 4, "COMPLETE"),
    ("one_below", "REJECTED", 4, "COMPLETE"),
    ("shares", "REJECTED", 4, "COMPLETE"),
    ("fee_room", "REJECTED", 4, "COMPLETE"),
    ("early", "FILLED", 2, "STOP_LOSS"),
    ("last_stop", "FILLED", 4, "STOP_LOSS"),
    ("no_stop", "FILLED", 4, "COMPLETE"),
])
def test_same_input_as_simulator(tmp_path, market, case, outcome, last, end):
    route, currency, qty, reference, minute, prices = market
    if case == "fee_room":
        qty = 1_000_000 // prices[0]
    threshold = 102 if case == "threshold" else 101
    model = "hold_only" if case == "hold_only" else "offline"
    config = dict(engine.DEFAULT, model=model, route=route, qty=qty, min_move_bps=threshold,
                  max_order_minor=qty * prices[0] - int(case == "one_below"),
                  max_shares=qty - int(case == "shares"),
                  stop_loss_bps={"early": 100, "last_stop": 600, "no_stop": 601}.get(case, 500))
    replay = strategy_replay.run(config.copy())
    shares = qty if outcome == "FILLED" else 0
    fees = 100 if shares else 0
    reason = "LIMIT_EXCEEDED" if outcome == "REJECTED" else None
    first = dict(route=route, currency=currency, model=model, at=minute + ":00.000Z",
                 price_minor=prices[0], reference_minor=reference, min_move_bps=threshold,
                 action="HOLD" if outcome == "HOLD" else "BUY")
    assert replay == dict(mode="STRATEGY_REPLAY", config=config, first_frame=first,
                          outcome=outcome, reason=reason, shares=shares, fees_minor=fees,
                          end_reason=end, end_at=minute + f":0{last}.000Z", end_price_minor=prices[last],
                          net_minor=shares * (prices[last] - prices[0]) - fees)
    assert all(type(replay[key]) is int for key in ("shares", "end_price_minor", "fees_minor", "net_minor"))

    # Only this reference arm owns a temporary account and runs the real local simulator.
    with closing(engine.Engine(tmp_path / "reference.db", db_mode="new")) as demo:
        demo.control(dict(action="configure", base_config=engine.DEFAULT, config=config.copy()))
        state = demo.control(dict(action="start", config=config.copy()))
        for _ in range(6):  # Five quotes plus the EOF tick, unless stopped first.
            if state["status"] != "RUNNING":
                break
            demo.tick()
            state = demo.state()

    assert state["config"] == replay["config"]
    assert state["first_frame"] == replay["first_frame"]
    assert state["status"] == ("STOPPED" if end == "STOP_LOSS" else "COMPLETE")
    assert (state["stop_reason"] or state["status"]) == replay["end_reason"]
    assert len(state["quotes"]) == last + 1
    assert state["quotes"][-1] == dict(route=route, at=replay["end_at"], price_minor=replay["end_price_minor"])
    if outcome == "HOLD":
        assert state["orders"] == []
    else:
        order, = state["orders"]
        assert (order["side"], order["status"], order["reason"]) == ("BUY", outcome, reason)
    account, = [row for row in state["accounts"] if row["currency"] == currency]
    assert account["shares"] == replay["shares"]
    assert account["reserved_minor"] == account["reserved_shares"] == 0
    assert account["cash_minor"] + account["shares"] * prices[last] - 1_000_000 == replay["net_minor"]
    assert sum(fill["fee_minor"] for fill in state["fills"]) == replay["fees_minor"]
    if shares:
        fill, = state["fills"]
        assert (fill["at"], fill["price_minor"], fill["qty"]) == (first["at"], prices[0], shares)
        metric, = state["metrics"]
        assert metric["currency"] == currency
        assert (metric["net_minor"], metric["fees_minor"]) == (replay["net_minor"], replay["fees_minor"])
        assert metric["closed_trades"] == 0 and metric["win_rate_bps"] is None
    else:
        assert state["fills"] == state["metrics"] == []


def test_invalid_model_never_opens_a_position(tmp_path, market, monkeypatch):
    route, _, qty, *_ = market

    def forbidden(*args, **kwargs):
        pytest.fail("invalid model reached risk or execution")

    monkeypatch.setattr(MarketGate, "preview", forbidden)
    monkeypatch.setattr(broker.Simulator, "__init__", forbidden)
    with closing(engine.Engine(tmp_path / "invalid.db", db_mode="new")) as demo:
        before = demo.state()
        for value in (None, "", "unknown", ["offline", "hold_only"]):
            config = dict(engine.DEFAULT, route=route, qty=qty, model=value, min_move_bps=101)
            with pytest.raises(ValueError, match="INVALID_CONFIG"):
                strategy_replay.run(config)
            with pytest.raises(ValueError, match="INVALID_CONFIG"):
                demo.control(dict(action="configure", base_config=before["config"], config=config))
            assert demo.state() == before


def test_read_checked_model_action_instead_of_recomputing(market, monkeypatch):
    route, _, qty, *_ = market

    def hold(market, at, *args):
        return dict(route=market, at=at, action="HOLD")

    monkeypatch.setattr(personal, "_offline", hold)
    result = strategy_replay.run(dict(engine.DEFAULT, route=route, qty=qty, min_move_bps=101))
    assert result["first_frame"]["action"] == result["outcome"] == "HOLD"
    assert result["fees_minor"] == result["shares"] == result["net_minor"] == 0


def test_preview_only_and_no_history(market, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("unexpected account or execution path")

    route, _, qty, *_ = market
    monkeypatch.setattr("sqlite3.connect", forbidden)
    monkeypatch.setattr(engine.Engine, "__init__", forbidden)
    monkeypatch.setattr(broker.Simulator, "__init__", forbidden)
    monkeypatch.setattr(MarketGate, "enter", forbidden)
    config = dict(engine.DEFAULT, route=route, qty=qty, min_move_bps=101)
    result = strategy_replay.run(config)
    assert result["outcome"] == "FILLED"
    result["config"]["qty"] = 0
    assert config["qty"] == qty
    assert strategy_replay.run(dict(config, min_move_bps=102))["outcome"] == "HOLD"
    assert strategy_replay.run(config)["shares"] == qty
    for field in ("orders", "first_frame", "account_id", "db", "cursor"):
        with pytest.raises(ValueError, match="INVALID_CONFIG"):
            strategy_replay.run(dict(config, **{field: None}))


def test_unavailable_data_is_not_a_flat_result(market, monkeypatch):
    route, _, qty, *_ = market
    config = dict(engine.DEFAULT, route=route, qty=qty, min_move_bps=101)
    tape = personal._tape(route, 0)
    with monkeypatch.context() as patch:
        patch.setitem(personal._TAPES, route, replace(tape, prices=(*tape.prices[:4], None)))
        # A stop at index 3 cannot see the damaged final mark. A HOLD must reach it.
        assert strategy_replay.run(config)["end_reason"] == "STOP_LOSS"
        with pytest.raises(ValueError, match="INVALID_QUOTE"):
            strategy_replay.run(dict(config, min_move_bps=102))
        patch.setitem(personal._TAPES, route, replace(tape, prices=tape.prices[:4]))
        with pytest.raises(ValueError, match="MISSING_FRAME"):
            strategy_replay.run(dict(config, stop_loss_bps=601))
    with monkeypatch.context() as patch:
        patch.setattr(personal, "_offline", lambda *args: None)
        with pytest.raises(ValueError, match="INVALID_SIGNAL"):
            strategy_replay.run(config)


@pytest.mark.parametrize("change", [{"primary": "RISK_UNKNOWN"}, {"quote_hash": None}, {"reserved_delta": 1}])
def test_bad_preview_is_not_a_fill_or_limit_rejection(market, change, monkeypatch):
    route, _, qty, *_ = market
    preview = MarketGate.preview

    def faulty(*args):
        return replace(preview(*args), **change)

    monkeypatch.setattr(MarketGate, "preview", faulty)
    with pytest.raises(ValueError, match="PREVIEW_UNAVAILABLE"):
        strategy_replay.run(dict(engine.DEFAULT, route=route, qty=qty))
