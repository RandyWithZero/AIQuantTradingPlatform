"""Two synthetic stock backtests, isolated from the desk and its account."""

from datetime import timezone
from fractions import Fraction

from .event_engine import BT_VERSION, BacktestUnavailable, simulate
from .micro import MARKETS, STRATEGY, sample, validate_strategy


def validate_config(config):
    """Check both markets without loading the backtest engine."""
    if type(config) is not dict or config.keys() != MARKETS.keys():
        raise ValueError("INVALID_BACKTEST_CONFIG")
    settings = {}
    for route in MARKETS:
        row = config[route]
        if type(row) is not dict or row.keys() != {"qty", "min_move_bps"}:
            raise ValueError("INVALID_BACKTEST_CONFIG")
        validate_strategy(route, **row)
        settings[route] = row.copy()
    return settings


def _buy_outcome(points):
    """The fixed tape has at most one entry and one quote opportunity for it."""
    outcome = "UNFILLED"
    for i, decision in enumerate(points):
        if decision.signal is None:
            continue
        if decision.signal == 0:
            outcome = "NOT_TRIGGERED"
            continue
        if i + 1 == len(points):
            return "UNFILLED"
        quote = points[i + 1]
        trade = quote.trade
        if (trade and trade.shares > 0 and trade.signal == decision.event
                and trade.quote == quote.event):
            return "FILLED"
        return quote.reason or "UNFILLED"
    return outcome


def _utc_ms(at):
    return at.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _metrics(route, result):
    # Count flat-to-flat cycles from actual estimates only. A target of zero,
    # a mark or an unresolved position is never a completed round trip.
    shares = pnl = fees = closed = wins = 0
    trades = []
    for trade in result.trades:
        trades.append(dict(
            side="BUY" if trade.shares > 0 else "SELL", qty=abs(trade.shares),
            at=_utc_ms(trade.at),
            price_minor=trade.price, fee_minor=trade.fee,
        ))
        shares += trade.shares
        fees += trade.fee
        pnl -= trade.shares * trade.price + trade.fee
        if shares == 0:
            closed += 1
            wins += int(pnl > 0)
            pnl = 0

    net, drawdown = result.profit, result.drawdown
    return dict(
        strategy=STRATEGY, route=route, currency=MARKETS[route].currency,
        initial_minor=result.initial, trades=trades,
        buy_outcome=_buy_outcome(result.points),
        net_minor=net, fees_minor=fees,
        return_bps=None if net is None else round(Fraction(net * 10_000, result.initial)),
        drawdown_points=[dict(at=_utc_ms(p.at), equity_minor=p.equity) for p in result.drawdown_points],
        max_drawdown_bps=None if drawdown is None else round(drawdown * 10_000),
        closed_trades=closed,
        win_rate_bps=round(Fraction(wins * 10_000, closed)) if closed else None,
    )


def run(config):
    """Validate both markets before replay. Only the fixed tapes supply prices."""
    settings = validate_config(config)
    metrics, engines = [], []
    for route, params in settings.items():
        result = simulate(route, sample(route), **params)
        metrics.append(_metrics(route, result))
        engines.append(result.engine)
    report = dict(mode="BACKTEST", config=settings, metrics=metrics)
    if len(engines) == 2 and engines[0] == engines[1] == ("bt", BT_VERSION):
        name, version = engines[0]
        report["engine"] = dict(name=name, version=version)
    return report


if __name__ == "__main__":
    import argparse
    import json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--us-qty", type=int, default=MARKETS["US-S"].size)
    parser.add_argument("--hk-qty", type=int, default=MARKETS["HK-S"].size)
    parser.add_argument("--us-min-move-bps", type=int, default=0)
    parser.add_argument("--hk-min-move-bps", type=int, default=0)
    args = parser.parse_args()
    try:
        result = run({
            "US-S": dict(qty=args.us_qty, min_move_bps=args.us_min_move_bps),
            "HK-S": dict(qty=args.hk_qty, min_move_bps=args.hk_min_move_bps),
        })
    except BacktestUnavailable as exc:
        raise SystemExit(str(exc)) from None
    print(json.dumps(result, allow_nan=False))
