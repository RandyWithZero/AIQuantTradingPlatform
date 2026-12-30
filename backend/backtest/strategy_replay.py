"""Replay a saved demo configuration from a flat, synthetic start. No execution."""

import json
from datetime import timedelta
from hashlib import sha256

from backend.core.personal import _OPENING
from backend.data.outbox import SCOPE, digest
from backend.options.chain import Context
from backend.personal import engine
from backend.personal.broker import FEE, quote_bytes
from backend.risk.markets.checks import Evidence, Request, instant, require
from backend.risk.markets.gate import MarketGate
from backend.risk.model import Limits, Mandate, Portfolio, Session

from . import personal

_LAST_INDEX = 4  # The demo tape has a fixed valuation horizon even if a quote is missing.


def _preview(config, tick):
    """Use the stock gate's non-reserving preview with a fresh synthetic portfolio."""
    route, now = tick["route"], tick["at"]
    raw = quote_bytes(config, tick)
    stock = json.loads(raw)["snapshot"]["binding"]
    currency = engine.CURRENCY[route]
    expiry = (instant(now) + timedelta(seconds=10)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    request = Request("preview", "preview-stock", "run", "v2", expiry, sha256(raw).hexdigest(), raw)
    boundary = Context(*SCOPE, True, True, True, "2.0.0", False, False)
    portfolio = Portfolio(SCOPE, "flat", now, currency, _OPENING, 0, 0, (), 0, 0, 0, True)
    # Match the personal opening policy. The order cap is gross, but cash must
    # also cover the local fee outside the zero-fee market-v2 quote.
    limits = Limits(config["max_shares"], min(config["max_order_minor"], _OPENING - FEE),
                    config["max_shares"], 1_000_000, 10000, 10, 100_000, 100_000, 5)
    policy = digest(config)
    mandate = Mandate(SCOPE, "run", "v2", stock["market"], stock["instrument_id"], "STOCK",
                      "BUY", "LIMIT", "DAY", currency, stock["tick_minor"], 0,
                      now, expiry, 1, policy, limits)
    evidence = Evidence(Session(boundary, "relay", "RISK", "PREVIEW"), now, 0, (raw,),
                        mandate, portfolio, 1, policy, strategy_enabled=True, entitled=True,
                        connected=True, healthy=True, reconciled=True, frozen=False,
                        revoked=False, kill_switch=False)
    gate = MarketGate(lambda stage, market: evidence)
    audit = gate.preview(route, request)
    require(audit.stage == "PREVIEW" and audit.route == route and audit.at == now
            and audit.quote_hash == request.quote_hash and audit.reserved_delta == 0
            and audit.primary in ("SIM_PREVIEW", "LIMIT_EXCEEDED"), "PREVIEW_UNAVAILABLE")
    return audit.primary


def _point(config, index, tape):
    route = config["route"]
    point = personal.frame(route, index, config)
    require(point is not None and point["at"] == tape.at(index), "MISSING_FRAME")
    price, signal = point["price_minor"], point["signal"]
    require(type(price) is int and price == tape.prices[index], "INVALID_QUOTE")
    require(type(signal) is dict and type(signal.get("qty")) is int and
            (signal == dict(action="HOLD", qty=0) or
             (index == 0 and signal == dict(action="BUY", qty=config["qty"]))), "INVALID_SIGNAL")
    return dict(route=route, at=point["at"], price_minor=price), signal["action"]


def run(config):
    """One market, saved settings only. Stop on the first loss breach or the final mark."""
    require(type(config) is dict and config.keys() == engine.DEFAULT.keys(), "INVALID_CONFIG")
    config = engine.settings(config)
    route = config["route"]
    currency = engine.CURRENCY[route]
    tape = personal._tape(route, 0)
    opening, action = _point(config, 0, tape)
    first = dict(opening, currency=currency, model=config["model"], action=action,
                 min_move_bps=config["min_move_bps"], reference_minor=tape.reference)

    outcome, reason = "HOLD", None
    shares = fees = 0
    if action == "BUY":
        if _preview(config, opening) == "LIMIT_EXCEEDED":
            outcome, reason = "REJECTED", "LIMIT_EXCEEDED"
        else:
            outcome, shares, fees = "FILLED", config["qty"], FEE

    # The standard tape has no opening delay, manual exit or later entry.
    # Supply only the in-memory position fields used by the shared stop rule.
    entry = opening["price_minor"]
    position = dict(accounts=[dict(currency=currency, shares=shares)],
                    fills=[dict(currency=currency, price_minor=entry)] if shares else [])
    end_reason = "COMPLETE"
    tick = opening
    for index in range(1, _LAST_INDEX + 1):
        tick, _ = _point(config, index, tape)
        if engine.stop_reached(position, tick, config):
            end_reason = "STOP_LOSS"
            break
    net = shares * (tick["price_minor"] - entry) - fees
    return dict(mode="STRATEGY_REPLAY", config=config, first_frame=first,
                outcome=outcome, reason=reason, end_reason=end_reason,
                end_at=tick["at"], end_price_minor=tick["price_minor"],
                shares=shares, fees_minor=fees, net_minor=net)
