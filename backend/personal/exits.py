"""Explicit long-only reductions for the personal desk. Never issue a BUY ticket for a SELL."""

from datetime import timedelta

from backend.backtest.micro import Event, MARKETS, estimate
from backend.data.outbox import SCOPE, digest
from backend.simulator.markets.evidence import encode, instant, require

from .broker import FEE


def available(state):
    return (state["status"] == "PAUSED" and bool(state["quotes"]) and not state["valuation_invalid"]
            and all(r["status"] in ("FILLED", "REJECTED") for r in state["orders"]))


def validate_request(state, request):
    qty = request.get("qty")
    require(available(state)
            and set(request) == {"action", "qty", "exit_id"}
            and type(request["exit_id"]) is str and request["exit_id"] == state.get("exit_id")
            and type(qty) is int and 0 < qty <= 999_999_999
            and (state["config"]["route"] == "US-S" or qty % 100 == 0)
            and all(r.get("exit_id") != request["exit_id"] for r in state["orders"]), "CONTROL_DENIED")


def denial(config, qty, shares):
    if shares == 0:
        return "NO_POSITION"
    if qty > shares:
        return "INSUFFICIENT_SHARES"
    if qty > config["max_shares"]:
        return "LIMIT_EXCEEDED"
    return None


def plan(config, token, qty, previous, tick, fills, shares):
    """Bind the exact opening history, single-use request and next quote under the account lock."""
    route = config["route"]
    market = MARKETS[route]
    key = digest([*SCOPE, "SELL", token])
    row = dict(key=key, order_id="I" + key, exit_id=token, side="SELL", config=config,
               strategy=config["strategy"], currency=market.currency, qty=qty, **previous)
    reason = denial(config, qty, shares)
    if not reason:
        if tick is None:
            reason = "NO_NEXT_QUOTE"
        else:
            price = tick["price_minor"]
            require(previous["route"] == tick["route"] == route and type(price) is int
                    and price > 2 * market.tick and price % market.tick == 0
                    and instant(tick["at"]) - instant(previous["at"]) == timedelta(seconds=1),
                    "INVALID_QUOTE")
            if qty * price > config["max_order_minor"]:
                reason = "LIMIT_EXCEEDED"
    if reason:
        return dict(row, status="REJECTED", reason=reason)
    row.update(at=tick["at"], price_minor=price - 2 * market.tick, fee_minor=FEE,
               execution_id="X" + key, previous=previous, quote=tick, prior=digest(fills),
               shares_before=shares, reason=None)
    return dict(row, status="READY", binding=digest(row), reserved_shares=qty)


def _attempt(row):
    return digest(["LOCAL_SIM", row["binding"]])


def claim(row):
    require(row["status"] == "READY", "ALREADY_ATTEMPTED")
    return dict(row, status="ATTEMPTED", attempt=_attempt(row))


def _callback(row, price, fee):
    return encode(dict(environment=SCOPE[0], account_id=SCOPE[1], source="LOCAL_SIM",
                       attempt=row["attempt"], binding=row["binding"], side="SELL",
                       order_id=row["order_id"], execution_id=row["execution_id"],
                       route=row["route"], currency=row["currency"], at=row["at"],
                       qty=row["qty"], price_minor=price, fee_minor=fee)).decode()


def execute(row, cash):
    """One in-process match on the next personal tape point, never a backtest replay."""
    require(row["status"] == "ATTEMPTED", "ATTEMPT_REQUIRED")
    when, now = instant(row["previous"]["at"]), instant(row["at"])
    decision = Event(row["key"], "B", when, when, when, row["previous"]["price_minor"])
    quote = Event(digest(row["quote"]), "Q", now, now, now, row["quote"]["price_minor"])
    trade, reason = estimate(decision, quote, now, -row["qty"], cash, MARKETS[row["route"]].tick, 1)
    require(trade is not None, reason or "MATCH_FAILED")
    require(trade.signal == decision.id and trade.quote == quote.id and trade.at == now
            and all(type(n) is int for n in (trade.shares, trade.price, trade.fee, trade.cash))
            and trade.shares == -row["qty"] and trade.price == row["price_minor"]
            and trade.fee == FEE and trade.cash == cash + row["qty"] * trade.price - FEE,
            "EXIT_MATCH_MISMATCH")
    return dict(row, status="CONFIRMED", callback=_callback(row, trade.price, trade.fee))


def verified_fill(row):
    require(row["status"] in ("CONFIRMED", "FILLED")
            and row["callback"] == _callback(row, row["price_minor"], FEE), "CALLBACK_MISMATCH")
    return {k: row[k] for k in ("strategy", "route", "currency", "order_id", "execution_id",
                                "at", "side", "qty", "price_minor", "fee_minor")}


def verify(row, previous, fills, shares):
    """Reconcile against the *preceding* fills. Do not invoke the matcher on restart."""
    cfg = row["config"]
    qty = row["qty"]
    require(type(qty) is int and 0 < qty <= shares and (cfg["route"] == "US-S" or qty % 100 == 0),
            "INVALID_QUANTITY")
    expected = plan(cfg, row["exit_id"], qty, previous, row["quote"], fills, shares)
    require(expected["status"] == "READY", "EXIT_UNAUTHORIZED")
    if row["status"] != "READY":
        expected.update(status="ATTEMPTED", attempt=_attempt(expected))
    if row["status"] in ("CONFIRMED", "FILLED"):
        expected.update(status=row["status"], callback=_callback(expected, expected["price_minor"], FEE))
        if row["status"] == "FILLED":
            expected["reserved_shares"] = 0
    require(encode(expected) == encode(row), "EXIT_MISMATCH")
