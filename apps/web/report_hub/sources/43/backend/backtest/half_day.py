"""GOO-109 half-day-v1. Synthetic equity quotes, fixed UTC cutoffs, local cents."""

import json
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from backend.data.market_quotes import screen

from .micro import INITIAL, MARKETS, SEED, STRATEGY, Event, _run, sample
from .overnight import MS, Overnight, money, stamp

EXAMPLES = json.loads((Path(__file__).resolve().parents[2] /
                       "contracts/market-v2/examples.json").read_bytes())
# Independent probes of the repository calendar. Do not infer missing sessions.
CLOSE = {"US-S": datetime.fromisoformat("2026-03-10T17:00:00Z"),
         "HK-S": datetime.fromisoformat("2026-03-10T04:00:00Z")}
LATER_OPEN = {"US-S": datetime.fromisoformat("2026-03-20T13:30:00Z"),
              "HK-S": datetime.fromisoformat("2026-03-20T01:30:00Z")}
# Offsets in milliseconds from the early close: (quote source, evaluation).
PROBES = {"before": (-1, -1), "at": (-1, 0), "after": (-1, 1),
          "new-at": (0, 0), "new-after": (1, 1)}


def quote_check(route, event, at):
    """Send one visible synthetic observation through the market-v2 reader."""
    market = MARKETS[route]
    template = EXAMPLES[route]
    snapshot = dict(template, as_of=stamp(event.source), price_minor=event.price,
                    qty=market.size, lots=market.size // template["binding"]["lot_size"])
    quote = dict(snapshot=snapshot, snapshot_id=event.id, license="SYNTHETIC_ONLY",
                 received_at=stamp(event.received), available_at=stamp(event.available),
                 delayed=False, adjustment_version="raw-v1",
                 bid_minor=event.price - market.tick, ask_minor=event.price + market.tick)
    try:
        screen(route, stamp(at), json.dumps(quote).encode())
    except ValueError as exc:
        if str(exc) not in {"SESSION_CLOSED", "CALENDAR_UNKNOWN", "QUOTE_STALE"}:
            raise
        return str(exc)
    return None


def tape(route, case):
    """Use the first two bar prices and both quote midpoints from micro-129."""
    close = CLOSE[route]
    a, b, buy, _, mark = sample(route)

    def timed(event, source):
        return replace(event, source=source, received=source + MS, available=source + 2 * MS)

    bars = (timed(a, close - timedelta(minutes=2)), timed(b, close - timedelta(minutes=1)))
    later = timed(mark, LATER_OPEN[route])
    if case == "no-slot":
        # No intervening observation to clear the outstanding target.
        return (*bars, later)
    if case == "afternoon" and route == "HK-S":
        source = close + timedelta(hours=1)
    else:
        source = close + PROBES[case][0] * MS
    quote = replace(buy, source=source, received=source, available=source)
    return (*bars, quote, later)


def schedule(route, case):
    # Never derive the evaluation clock from the caller's observation.
    slots = tape(route, case)
    if case in PROBES:
        a, b, quote, later = slots
        cutoff = CLOSE[route] + PROBES[case][1] * MS
        return a, b, replace(quote, available=cutoff), later
    return slots


def replay(route, case, events, *, benchmark=False, cost=1):
    result = _run(route, events, benchmark, cost, INITIAL, slots=schedule(route, case),
                  quote_check=quote_check)
    return Overnight(result.initial, result.points)


def main():
    print(f"SYNTHETIC ONLY | half-day-v1 | {STRATEGY} | seed={SEED}")
    for route, market in MARKETS.items():
        cases = [*PROBES, "no-slot"]
        if route == "HK-S":
            cases.append("afternoon")
        for case in cases:
            events = tape(route, case)
            for label, hold in (("strategy", False), ("buy & hold", True)):
                result = replay(route, case, events, benchmark=hold)
                print(route, market.currency, case, label, sep=" | ")
                print("id | source UTC | cutoff UTC | target | fill | cash | shares | fees | equity | status")
                for e, p in zip(events, result.points, strict=True):
                    fill = "-" if not p.trade else f"{p.trade.shares:+d}@{money(p.trade.price)}"
                    print(p.event, stamp(e.source), stamp(p.at), "-" if p.signal is None else p.signal,
                          fill, money(p.cash), p.shares, money(p.fees), money(p.equity),
                          p.reason or "OK", sep=" | ")
                loss = "NA" if result.drawdown is None else f"{result.drawdown:.3%}"
                print(f"fills={len(result.trades)} net={money(result.profit)} "
                      f"turnover={result.turnover:.3%} max_drawdown={loss}")


if __name__ == "__main__":
    main()
