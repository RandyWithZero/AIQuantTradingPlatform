"""Synthetic signal boundary only. No broker, ledger or running application."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from backend.backtest import personal


@pytest.fixture(params=["US-S", "HK-S"])
def config(request):
    return dict(strategy="demo", model="offline", route=request.param,
                qty=10 if request.param == "US-S" else 200,
                max_shares=200, max_order_minor=500_000, stop_loss_bps=500)


def test_open_matches_handoff_then_marks_only(config):
    route = config["route"]
    root = Path(__file__).resolve().parents[2] / "contracts/simulator-handoff/stock"
    handoff = json.loads((root / f"{route}.json").read_bytes())
    quote = json.loads(handoff["oms_request"]["quote"])
    first = personal.frame(route, 0, config)
    assert first == {
        "at": handoff["clock"], "price_minor": quote["ask_minor"],
        "signal": {"action": "BUY", "qty": quote["snapshot"]["qty"]},
    }
    assert first["at"] == quote["received_at"] == quote["available_at"] == quote["snapshot"]["as_of"]
    prices = (1020, 990, 950, 940) if route == "US-S" else (2040, 1980, 1900, 1880)
    for index, price in enumerate(prices, 1):
        point = personal.frame(route, index, config)
        assert point == {
            "at": handoff["clock"][:17] + f"{index:02d}.000Z",
            "price_minor": price, "signal": {"action": "HOLD", "qty": 0},
        }
    assert personal.frame(route, 5, config) is None
    # No shared signal dictionary or cursor across a restart.
    first["signal"]["qty"] = 0
    assert personal.frame(route, 0, config)["signal"]["qty"] == config["qty"]


def test_configurable_threshold_and_size_never_clamp_to_risk_limits(config):
    route = config["route"]
    qty = 3 if route == "US-S" else 100
    settings = dict(config, qty=qty, max_shares=1, max_order_minor=1)
    # 10 / 990 and 20 / 1980 both exceed 101 bps but fall short of 102.
    buy = personal.frame(route, 0, dict(settings, min_move_bps=101))
    assert buy["signal"] == {"action": "BUY", "qty": qty}
    for index in (0, 1):
        hold = personal.frame(route, index, dict(settings, min_move_bps=102))
        assert hold["signal"] == {"action": "HOLD", "qty": 0}


def test_only_selected_builtin_runs(config, monkeypatch):
    route = config["route"]
    original = dict(config, min_move_bps=101)
    watch = dict(original, model="hold_only")
    buy = personal.frame(route, 0, original)
    assert buy["signal"] == dict(action="BUY", qty=config["qty"])

    def unexpected(*args):
        pytest.fail("unselected threshold model ran")

    with monkeypatch.context() as patch:
        patch.setattr(personal, "_offline", unexpected)
        assert personal.frame(route, 0, watch) == dict(buy, signal=dict(action="HOLD", qty=0))
        for index in range(5):
            point = personal.frame(route, index, watch)
            assert point["signal"] == dict(action="HOLD", qty=0)
            assert personal.predict(route, index, dict(model="hold_only", min_move_bps=101)) == dict(
                route=route, at=point["at"], action="HOLD")
        assert personal.frame(route, 5, watch) is None
        with pytest.raises(ValueError, match="^INVALID_CONFIG$"):
            personal.frame(route, 0, dict(watch, min_move_bps=False))
        tape = personal._TAPES[route]
        patch.setitem(personal._TAPES, route, replace(tape, prices=(None,)))
        with pytest.raises(ValueError, match="^INVALID_QUOTE$"):
            personal.frame(route, 0, watch)
    assert personal.frame(route, 0, original) == buy


def test_hold_only_cannot_return_buy_or_fall_back(config, monkeypatch):
    route = config["route"]
    watch = dict(config, model="hold_only", min_move_bps=101)

    def failed(*args):
        raise RuntimeError("offline adapter failure")

    monkeypatch.setattr(personal, "_hold_only", failed)
    with pytest.raises(ValueError, match="^MODEL_ERROR$"):
        personal.frame(route, 0, watch)
    # Even a correctly timed BUY is invalid for the observation-only model.
    monkeypatch.setattr(personal, "_hold_only", personal._offline)
    with pytest.raises(ValueError, match="^INVALID_SIGNAL$"):
        personal.predict(route, 0, dict(model="hold_only", min_move_bps=101))
    buy = personal.predict(route, 0, dict(model="offline", min_move_bps=101))
    monkeypatch.setattr(personal, "predict", lambda *args: buy)
    with pytest.raises(ValueError, match="^INVALID_SIGNAL$"):
        personal.frame(route, 0, watch)


def test_invalid_selection_never_invokes_either_model(config, monkeypatch):
    def unexpected(*args):
        pytest.fail("invalid selection reached an adapter")

    monkeypatch.setattr(personal, "_offline", unexpected)
    monkeypatch.setattr(personal, "_hold_only", unexpected)
    for value in (None, "", False, 0, "offline ", "HOLD_ONLY", "remote", ["offline", "hold_only"], {}):
        with pytest.raises(ValueError, match="^INVALID_CONFIG$"):
            personal.frame(config["route"], 0, dict(config, model=value))
        with pytest.raises(ValueError, match="^INVALID_CONFIG$"):
            personal.predict(config["route"], 0, dict(model=value))


@pytest.mark.parametrize("change", [
    {"model": "remote"}, {"strategy": "other"}, {"live_enabled": True},
    {"qty": True}, {"qty": 100.0}, {"qty": 0}, {"qty": -1},
    {"min_move_bps": False}, {"min_move_bps": -1}, {"stop_loss_bps": 10001},
    {"max_shares": None}, {"max_order_minor": 0},
])
def test_invalid_config(config, change):
    with pytest.raises(ValueError, match="INVALID_CONFIG"):
        personal.frame(config["route"], 0, dict(config, **change))


def test_exact_threshold_is_hold(config, monkeypatch):
    route = config["route"]
    tape = personal._TAPES[route]
    reference = tape.prices[0]
    prices = (reference * 101 // 100,)
    monkeypatch.setitem(personal._TAPES, route, replace(tape, reference=reference, prices=prices))
    point = personal.frame(route, 0, dict(config, min_move_bps=100))
    assert point["signal"] == {"action": "HOLD", "qty": 0}


def test_bad_cursor_route_and_lot(config):
    route = config["route"]
    for index in (False, -1, 0.0):
        with pytest.raises(ValueError, match="INVALID_CURSOR"):
            personal.frame(route, index, config)
    for unsupported in ("US-C", "US-P", "HK-C", "HK-P"):
        with pytest.raises(ValueError, match="INVALID_ROUTE"):
            personal.frame(unsupported, 0, dict(config, route=unsupported))
    with pytest.raises(ValueError, match="INVALID_CONFIG"):
        personal.frame("HK-S", 0, dict(config, route="US-S"))
    with pytest.raises(ValueError, match="INVALID_CONFIG"):
        personal.frame("HK-S", 0, dict(config, route="HK-S", qty=101))


def test_no_lookahead_or_bad_price_fallback(config, monkeypatch):
    route = config["route"]
    original = personal.frame(route, 0, config)
    tape = personal._TAPES[route]
    for price in (0, None, True, 1000.0, -5):
        changed = replace(tape, prices=(tape.prices[0], price))
        monkeypatch.setitem(personal._TAPES, route, changed)
        assert personal.frame(route, 0, config) == original
        with pytest.raises(ValueError, match="INVALID_QUOTE"):
            personal.frame(route, 1, config)
    if route == "HK-S":
        monkeypatch.setitem(personal._TAPES, route, replace(tape, prices=(2001,)))
        with pytest.raises(ValueError, match="INVALID_QUOTE"):
            personal.frame(route, 0, config)


def test_no_signal_on_malformed_or_failed_prediction(config, monkeypatch):
    route = config["route"]
    at = personal.frame(route, 0, config)["at"]
    valid = dict(route=route, at=at, action="BUY")
    for bad in (None, "BUY", {}, dict(valid, at=at.replace(".000", ".001")),
                dict(valid, route="US-P"), dict(valid, action=True),
                dict(valid, action="SELL"), dict(valid, qty=config["qty"]),
                dict(valid, order_type="MARKET")):
        monkeypatch.setattr(personal, "_offline", lambda *args: bad)
        with pytest.raises(ValueError, match="INVALID_SIGNAL"):
            personal.frame(route, 0, config)

    def failing(*args):
        raise RuntimeError("untrusted model details")

    monkeypatch.setattr(personal, "_offline", failing)
    with pytest.raises(ValueError, match="^MODEL_ERROR$"):
        personal.frame(route, 0, config)


def test_standalone_prediction_and_strategy_size(config):
    route = config["route"]
    at = "2026-03-09T13:30:00.000Z" if route == "US-S" else "2026-03-09T05:00:00.000Z"
    for threshold, action in [(101, "BUY"), (102, "HOLD")]:
        model = dict(model="offline", min_move_bps=threshold)
        decision = personal.predict(route, 0, model)
        assert decision == dict(route=route, at=at, action=action)
        decision["qty"] = 999
        assert personal.predict(route, 0, model) == dict(route=route, at=at, action=action)
        # A 2% rise on the next observation is a model BUY but a strategy HOLD.
        assert personal.predict(route, 1, model)["action"] == "BUY"
        assert personal.frame(route, 1, dict(config, **model))["signal"] == dict(action="HOLD", qty=0)
    assert personal.predict(route, 0, {"model": "offline"})["action"] == "BUY"
    assert personal.predict(route, 5, {"model": "offline"}) is None


@pytest.mark.parametrize("settings", [
    None, {}, {"model": "remote"}, {"model": "offline", "qty": 1},
    {"model": "offline", "min_move_bps": True}, {"model": "offline", "min_move_bps": 101.0},
    {"model": "offline", "min_move_bps": -1}, {"model": "offline", "min_move_bps": 10001},
])
def test_model_config_is_closed(settings):
    with pytest.raises(ValueError, match="^INVALID_CONFIG$"):
        personal.predict("US-S", 0, settings)


@pytest.mark.parametrize("fault", ["exception", "old_slot", "wrong_market", "quantity"])
def test_failed_prediction_never_reuses_previous_buy(config, monkeypatch, fault):
    route = config["route"]
    model = dict(model="offline", min_move_bps=101)
    previous = personal.predict(route, 0, model)
    assert previous["action"] == personal.frame(route, 0, config)["signal"]["action"] == "BUY"

    def faulty(market, at, *args):
        if fault == "exception":
            raise RuntimeError("private model details")
        if fault == "old_slot":
            return previous
        if fault == "wrong_market":
            return dict(previous, route="HK-S" if market == "US-S" else "US-S", at=at)
        return dict(previous, at=at, qty=config["qty"])

    code = "MODEL_ERROR" if fault == "exception" else "INVALID_SIGNAL"
    with monkeypatch.context() as patch:
        patch.setattr(personal, "_offline", faulty)
        with pytest.raises(ValueError, match=f"^{code}$"):
            personal.predict(route, 1, model)
        with pytest.raises(ValueError, match=f"^{code}$"):
            personal.frame(route, 1, dict(config, **model))
    assert personal.predict(route, 2, model)["action"] == "HOLD"


def test_strategy_passes_only_model_settings_and_rechecks_result(config, monkeypatch):
    route = config["route"]
    model = dict(model="offline", min_move_bps=101)
    good = personal.predict(route, 0, model)
    other = "HK-S" if route == "US-S" else "US-S"
    settings = dict(config, **model)
    invalid = [None, dict(good, route=other), dict(good, at=good["at"].replace(".000", ".001")),
               dict(good, qty=config["qty"])]
    responses = iter([good, ValueError("MODEL_ERROR"), *invalid])

    def substitute(market, index, parameters):
        assert (market, index, parameters) == (route, 0, model)
        result = next(responses)
        if isinstance(result, ValueError):
            raise result
        return result

    monkeypatch.setattr(personal, "predict", substitute)
    assert personal.frame(route, 0, settings)["signal"] == dict(action="BUY", qty=config["qty"])
    with pytest.raises(ValueError, match="^MODEL_ERROR$"):
        personal.frame(route, 0, settings)
    for _ in invalid:
        with pytest.raises(ValueError, match="^INVALID_SIGNAL$"):
            personal.frame(route, 0, settings)
