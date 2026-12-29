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
