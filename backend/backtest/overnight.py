"""Fixed two-session equity experiment with synthetic data and UTC cutoffs."""

import argparse
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from decimal import Decimal

from .micro import INITIAL, MARKETS, SEED, STRATEGY, Event, Replay, _run, sample


# UTC, cents per share. The March 9 US open is one UTC hour earlier.
# Q = raw midpoint, B = closed minute. The first three observations use
# the original buy setup, on the same Friday for both markets.
TAIL = {
    "US-S": (
        ("2026-03-06T20:59:59Z", "Q", 11000),
        ("2026-03-09T13:30:00Z", "Q", 9000),
        ("2026-03-09T13:31:00Z", "B", 10000),
        ("2026-03-09T13:32:00Z", "B", 9900),
        ("2026-03-09T13:32:01Z", "Q", 10200),
        ("2026-03-09T13:33:01Z", "Q", 10400),
    ),
    "HK-S": (
        ("2026-03-06T07:59:59Z", "Q", 1100),
        ("2026-03-09T01:30:00Z", "Q", 850),
        ("2026-03-09T01:31:00Z", "B", 1000),
        ("2026-03-09T01:32:00Z", "B", 995),
        ("2026-03-09T01:32:01Z", "Q", 1050),
        ("2026-03-09T01:33:01Z", "Q", 1080),
    ),
}
MS = timedelta(milliseconds=1)


def schedule(route):
    first = sample(route)[:3]
    rows = [(e.source.replace(month=3, day=6), e.kind, e.price) for e in first]
    rows.extend((datetime.fromisoformat(at), kind, price) for at, kind, price in TAIL[route])
    return tuple(Event(f"{route[0]}{n}", kind, at, at + MS, at + 2 * MS, price)
                 for n, (at, kind, price) in enumerate(rows, 1))


@dataclass(frozen=True)
class Drawdown:
    rate: Decimal
    peak: datetime | None
    trough: datetime | None


def maximum(initial, points):
    """Earliest pair on ties. A gap can hide either extreme."""
    high, peak = initial, points[0].at
    worst = Drawdown(Decimal(0), None, None)
    for point in points:
        if point.equity is None:
            return None
        if point.equity > high:
            high, peak = point.equity, point.at
        loss = Decimal(high - point.equity) / high
        if loss > worst.rate:
            worst = Drawdown(loss, peak, point.at)
    return worst


class Overnight(Replay):
    """Use every scheduled observation instead of the single-day three-point grid."""

    @property
    def worst(self):
        return maximum(self.initial, self.points)

    @property
    def drawdown(self):
        worst = self.worst
        return None if worst is None else worst.rate


def replay(route, events, *, benchmark=False, cost=1):
    # Filter lunch quotes before matching. A stray print must not consume
    # the one opportunity after H2. The bar closing at 04:00 remains valid.
    if route == "HK-S":
        events = tuple(e for e in events if not (
            e.kind == "Q" and time(4) <= e.source.time() < time(5)))
    result = _run(route, events, benchmark, cost, INITIAL, slots=schedule(route))
    return Overnight(result.initial, result.points)


def stamp(at):
    return "NA" if at is None else at.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def money(value):
    return "NA" if value is None else f"{Decimal(value) / 100:.2f}"


def report(route, *, missing_open=False):
    tape = schedule(route)
    if missing_open:
        tape = tape[:4] + tape[5:]
    print(f"\n{route} {MARKETS[route].currency} | initial={money(INITIAL)}")
    for label, hold in (("strategy", False), ("buy & hold", True)):
        result = replay(route, tape, benchmark=hold)
        print(label, "| UTC | target | fill | cash | shares | fees | equity | status")
        for p in result.points:
            signal = "-" if p.signal is None else str(p.signal)
            fill = "-" if not p.trade else f"{p.trade.shares:+d}@{money(p.trade.price)}"
            print(p.event, stamp(p.at), signal, fill, money(p.cash), p.shares,
                  money(p.fees), money(p.equity), p.reason or "OK", sep=" | ")
        worst = result.worst
        if worst is None:
            print("max_drawdown=NA peak=NA trough=NA")
        else:
            print(f"max_drawdown={worst.rate:.6%} peak={stamp(worst.peak)} "
                  f"trough={stamp(worst.trough)}")
        print(f"net={money(result.profit)} turnover={result.turnover:.3%} "
              f"fills={len(result.trades)} points={len(result.points)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--missing-open", action="store_true",
                        help="omit each second-day opening quote")
    args = parser.parse_args()
    print(f"SYNTHETIC ONLY | overnight-v1 | {STRATEGY} | seed={SEED}")
    for route in MARKETS:
        report(route, missing_open=args.missing_open)


if __name__ == "__main__":
    main()
