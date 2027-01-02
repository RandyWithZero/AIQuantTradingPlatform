"""Fixed synthetic delisting at U4/H4. Money is in local minor units."""

import json
from dataclasses import asdict, replace
from datetime import datetime

from .micro import MARKETS, STRATEGY, replay, sample
from .recovery import resume, save_after_buy


SCENARIOS = ("settled", "unknown")
PAYOUT_MINOR = {"US-S": 8000, "HK-S": 800}


def tape(route, scenario):
    """Keep the fifth quote as a guard against trading after delisting."""
    if scenario not in SCENARIOS:
        raise ValueError("unknown delisting scenario")
    events = sample(route)
    price = PAYOUT_MINOR[route] if scenario == "settled" else None
    terminal = replace(events[3], kind="D", price=price)
    return (*events[:3], terminal, events[4])


def replay_pair(route, scenario, *, benchmark=False):
    """Return (continuous, resumed) as the original micro.Replay objects."""
    events = tape(route, scenario)
    continuous = replay(route, events, benchmark=benchmark)
    saved = save_after_buy(route, events[:3], benchmark=benchmark)
    # Redeliver both the already committed buy and the terminal event.
    resumed = resume(route, saved, (events[2], events[3], events[3], events[4]),
                     benchmark=benchmark)
    if continuous != resumed:
        raise ValueError(f"{route}/{scenario}: delisting replay mismatch")
    end = continuous.points[-1]
    reason = "SETTLEMENT_UNKNOWN" if events[3].price is None else None
    if (len(continuous.points) != 4 or end.event != events[3].id or end.reason != reason
            or end.trade is not None or end.signal is not None):
        raise ValueError(f"{route}/{scenario}: invalid terminal point")
    return continuous, resumed


def _utc_fields(items):
    return {k: v.isoformat(timespec="milliseconds").replace("+00:00", "Z")
            if isinstance(v, datetime) else v for k, v in items}


def _ledger(result):
    buy, end = result.points[-2:]
    unknown = end.reason == "SETTLEMENT_UNKNOWN"
    return {
        "initial_minor": result.initial, "cash_minor": end.cash, "shares": end.shares,
        "pending_shares": end.shares if unknown else 0,
        "settlement_minor": None if unknown else end.cash - buy.cash,
        "equity_minor": end.equity, "net_minor": result.profit, "fees_minor": end.fees,
        "drawdown": None if result.drawdown is None else f"{result.drawdown:.3%}",
        "reason": end.reason, "points": [asdict(p, dict_factory=_utc_fields) for p in result.points],
    }


def market(route):
    """Return both scenarios, books and paths. A missing comparison stays null."""
    scenarios = {}
    for scenario in SCENARIOS:
        row = {"price_minor": tape(route, scenario)[3].price}
        for book, hold in (("strategy", False), ("hold", True)):
            continuous, resumed = replay_pair(route, scenario, benchmark=hold)
            row[book] = {"continuous": _ledger(continuous), "resumed": _ledger(resumed)}
        strategy = row["strategy"]["continuous"]["net_minor"]
        hold_net = row["hold"]["continuous"]["net_minor"]
        row["comparison_minor"] = None if None in (strategy, hold_net) else strategy - hold_net
        scenarios[scenario] = row
    return {"currency": MARKETS[route].currency, "scenarios": scenarios}


def main():
    report = {"source": "synthetic-delisting-v1", "strategy": STRATEGY,
              "markets": {route: market(route) for route in MARKETS}}
    print(json.dumps(report, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
