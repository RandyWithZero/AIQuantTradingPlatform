"""Fixed local stock tape and one offline opening signal. No execution path."""

from dataclasses import dataclass


@dataclass(frozen=True)
class _Tape:
    minute: str
    lot: int
    tick: int
    reference: int
    prices: tuple[int, ...]

    def at(self, index):
        return f"{self.minute}:{index:02d}.000Z"


# Frame zero matches the stock handoff clock and raw ask. The reference is
# a synthetic previous close, never a fill or an extra step in the cursor.
_TAPES = {
    "US-S": _Tape("2026-03-09T13:30", 1, 1, 990, (1000, 1020, 990, 950, 940)),
    "HK-S": _Tape("2026-03-09T05:00", 100, 5, 1980, (2000, 2040, 1980, 1900, 1880)),
}
_FIELDS = {"strategy", "model", "route", "qty", "max_shares", "max_order_minor", "stop_loss_bps"}


def _tape(route, index):
    if type(route) is not str or route not in _TAPES:
        raise ValueError("INVALID_ROUTE")
    if type(index) is not int or index < 0:
        raise ValueError("INVALID_CURSOR")
    return _TAPES[route]


def _strategy_qty(route, config, lot):
    if type(config) is not dict or set(config) not in (_FIELDS, _FIELDS | {"min_move_bps"}):
        raise ValueError("INVALID_CONFIG")
    if config["route"] != route or config["strategy"] != "demo":
        raise ValueError("INVALID_CONFIG")
    for key in ("qty", "max_shares", "max_order_minor", "stop_loss_bps"):
        if type(config[key]) is not int or config[key] <= 0:
            raise ValueError("INVALID_CONFIG")
    if config["qty"] % lot or config["stop_loss_bps"] > 10_000:
        raise ValueError("INVALID_CONFIG")
    # Never resize to a limit here. The risk gate must see the actual request.
    return config["qty"]


def _offline(route, at, previous, price, threshold):
    rising = (price - previous) * 10_000 > previous * threshold
    return {"route": route, "at": at, "action": "BUY" if rising else "HOLD"}


def _checked_signal(result, route, at):
    if (type(result) is not dict or set(result) != {"route", "at", "action"}
            or any(type(value) is not str for value in result.values())
            or result["route"] != route or result["at"] != at
            or result["action"] not in ("BUY", "HOLD")):
        raise ValueError("INVALID_SIGNAL")
    return {"route": route, "at": at, "action": result["action"]}


def predict(route, index, config):
    """Evaluate a fixed synthetic observation. Only the strategy can assign size."""
    tape = _tape(route, index)
    if (type(config) is not dict or set(config) not in ({"model"}, {"model", "min_move_bps"})
            or type(config["model"]) is not str or config["model"] != "offline"):
        raise ValueError("INVALID_CONFIG")
    threshold = config.get("min_move_bps", 0)
    if type(threshold) is not int or not 0 <= threshold <= 10_000:
        raise ValueError("INVALID_CONFIG")
    if index >= len(tape.prices):
        return None

    previous = tape.prices[index - 1] if index else tape.reference
    price = tape.prices[index]
    for value in (previous, price):
        if type(value) is not int or value <= 0 or value % tape.tick:
            raise ValueError("INVALID_QUOTE")
    at = tape.at(index)
    try:
        result = _offline(route, at, previous, price, threshold)
    except Exception:
        raise ValueError("MODEL_ERROR") from None
    return _checked_signal(result, route, at)


def frame(route, index, config):
    """Apply the opening-only strategy to the current model signal."""
    tape = _tape(route, index)
    qty = _strategy_qty(route, config, tape.lot)
    model = {"model": config["model"], "min_move_bps": config.get("min_move_bps", 0)}
    result = predict(route, index, model)
    if index >= len(tape.prices):
        return None

    # Bind the response to the requested slot before applying any strategy quantity.
    at = tape.at(index)
    decision = _checked_signal(result, route, at)
    buy = index == 0 and decision["action"] == "BUY"
    signal = {"action": "BUY", "qty": qty} if buy else {"action": "HOLD", "qty": 0}
    return {"at": at, "price_minor": tape.prices[index], "signal": signal}
