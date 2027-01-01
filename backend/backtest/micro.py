"""Deterministic, synthetic, single-stock minute replay. All money is in cents."""

import csv
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from io import StringIO

INITIAL = 1_000_000
SEED = 129  # No sampling or fitting.
STRATEGY = "trend-2-v1"
# The calendar is part of this fixed experiment. HK H2 ends the morning
# session. The next tradable minute opens at 05:00 UTC, not 04:00.
SAMPLE = """\
id,key,as_of,kind,price
U1,US-S,2026-03-06T14:31:00.000Z,B,99.00
U2,US-S,2026-03-06T14:32:00.000Z,B,100.00
U3,US-S,2026-03-06T14:32:01.000Z,Q,101.00
U4,US-S,2026-03-06T14:33:00.000Z,B,99.00
U5,US-S,2026-03-06T14:33:01.000Z,Q,103.00
H1,HK-S,2026-01-05T03:59:00.000Z,B,9.90
H2,HK-S,2026-01-05T04:00:00.000Z,B,10.00
H3,HK-S,2026-01-05T05:00:01.000Z,Q,10.00
H4,HK-S,2026-01-05T05:01:00.000Z,B,9.95
H5,HK-S,2026-01-05T05:01:01.000Z,Q,11.00
"""
SAMPLE_SHA256 = sha256(SAMPLE.encode()).hexdigest()


@dataclass(frozen=True)
class Market:
    currency: str
    tick: int
    size: int


MARKETS = {"US-S": Market("USD", 1, 10), "HK-S": Market("HKD", 5, 100)}


@dataclass(frozen=True)
class Event:
    id: str
    kind: str
    source: datetime
    received: datetime
    available: datetime
    price: int | None  # raw close, quote midpoint, or delisting settlement
    closed: bool = True
    depth: int = 1000
    suspended: bool = False


def sample(route):
    events = []
    for row in csv.DictReader(StringIO(SAMPLE)):
        if row["key"] == route:
            source = datetime.fromisoformat(row["as_of"].replace("Z", "+00:00"))
            events.append(Event(row["id"], row["kind"], source,
                                source + timedelta(milliseconds=1),
                                source + timedelta(milliseconds=2),
                                int(Decimal(row["price"]) * 100)))
    return tuple(events)


@dataclass(frozen=True)
class Trade:
    signal: str
    quote: str
    at: datetime
    shares: int
    price: int
    spread: int
    slippage: int
    fee: int
    cash: int


@dataclass(frozen=True)
class Point:
    event: str
    at: datetime
    signal: int | None
    basis: tuple[Event, ...]
    trade: Trade | None
    reason: str | None
    cash: int
    shares: int
    equity: int | None


@dataclass(frozen=True)
class Replay:
    initial: int
    points: tuple[Point, ...]
    engine: tuple[str, str] | None = None

    @property
    def trades(self):
        return [p.trade for p in self.points if p.trade is not None]

    @property
    def profit(self):
        end = self.points[-1].equity
        return None if end is None else end - self.initial

    @property
    def turnover(self):
        return Decimal(sum(abs(t.shares) * t.price for t in self.trades)) / self.initial

    @property
    def drawdown_points(self):
        """Timed observations after initial capital on the fixed drawdown grid."""
        return self.points[-2:]

    @property
    def drawdown(self):
        peak = self.initial
        worst = Decimal(0)
        for p in self.drawdown_points:
            if p.equity is None:
                return None
            peak = max(peak, p.equity)
            worst = max(worst, Decimal(peak - p.equity) / peak)
        return worst


def invalid(event, slot, tick):
    if not event:
        return "MISSING"
    if not event.source <= event.received <= event.available:
        return "CLOCK_UNTRUSTED"
    if event.available > slot.available:
        return "NOT_VISIBLE"
    settlement = slot.id in ("U4", "H4") and event.kind == "D"
    if event.source != slot.source or (event.kind != slot.kind and not settlement):
        return "WRONG_SLOT"
    if settlement:
        if event.price is None or event.price < 0:
            return "SETTLEMENT_UNKNOWN"
        return None
    if event.kind == "B" and not event.closed:
        return "NOT_CLOSED"
    if event.suspended:
        return "SUSPENDED"
    minimum = 2 * tick if event.kind == "Q" else tick
    if event.price is None or event.price < minimum or event.price % tick:
        return "INVALID_PRICE"
    return None


def estimate(decision, quote, at, qty, cash, tick, cost):
    """One tick each for half-spread and adverse slippage."""
    if quote.source <= decision.available:
        return None, "NOT_AFTER_DECISION"
    if quote.depth < abs(qty):
        return None, "DEPTH"
    shift = cost * tick
    price = quote.price + (2 * shift if qty > 0 else -2 * shift)
    if price <= 0:
        return None, "INVALID_FILL"
    fee = cost * 100
    balance = cash - qty * price - fee
    if balance < 0:
        return None, "CASH"
    return Trade(decision.id, quote.id, at, qty, price,
                 abs(qty) * shift, abs(qty) * shift, fee, balance), None


def validate_strategy(route, qty, min_move_bps):
    if (type(qty) is not int or not 1 <= qty <= 999_999_999 or (route == "HK-S" and qty % 100)
            or type(min_move_bps) is not int or not 0 <= min_move_bps <= 10_000):
        raise ValueError("INVALID_BACKTEST_CONFIG")


def replay(route, events, *, benchmark=False, cost=1, initial=INITIAL, qty=None, min_move_bps=0):
    """One predeclared quote opportunity per decision, no carry to later slots."""
    market = MARKETS[route]
    if type(cost) is not int or cost not in (0, 1, 2) or type(initial) is not int or initial <= 0:
        raise ValueError("invalid experiment")
    size = market.size if qty is None else qty
    validate_strategy(route, size, min_move_bps)
    slots = sample(route)
    by_id = {e.id: e for e in events}
    if len(by_id) != len(events) or by_id.keys() - {s.id for s in slots}:
        raise ValueError("duplicate or unknown event")
    cash, shares = initial, 0
    target = None
    pending = None
    bars = []
    points = []
    for slot in slots:
        event = by_id.get(slot.id)
        mark_error = reason = invalid(event, slot, market.tick)
        signal = trade = None
        basis = ()
        if event and event.kind == "D" and reason in (None, "SETTLEMENT_UNKNOWN"):
            # Terminal distribution, never a sale. Preserve unresolved shares.
            if not reason:
                cash += shares * event.price
                shares = 0
            points.append(Point(slot.id, slot.available, None, (), None, reason,
                                cash, shares, None if reason else cash))
            break
        if slot.kind == "B":
            if reason:
                bars.clear()
            else:
                bars = [*bars[-1:], event]
                if len(bars) == 2:
                    # At zero threshold this is exactly the original b > a rule.
                    a, b = bars[0].price, bars[1].price
                    rising = (b - a) * 10_000 > a * min_move_bps
                    desired = size if benchmark or rising else 0
                    if desired != target:
                        signal = target = desired
                        basis = tuple(bars)
                        pending = slot if target != shares else None
        elif pending is not None:
            if not reason:
                trade, reason = estimate(pending, event, slot.available, target - shares,
                                         cash, market.tick, cost)
                if trade:
                    cash, shares = trade.cash, target
            pending = None
        # A failed execution can still have a valid mark (e.g. insufficient depth).
        equity = None if mark_error else cash + shares * event.price
        points.append(Point(slot.id, slot.available, signal, basis, trade, reason,
                            cash, shares, equity))
    return Replay(initial, tuple(points))


def verify_prefixes(route, events, reference):
    """Compare actual signals, inputs, positions and trades, not just final P&L."""
    # With n=3 this includes F1: change U4 to 110 and U5 to 80.
    shocks = {"U4": 11000, "U5": 8000, "H4": 1100, "H5": 800}
    for n in range(1, len(events)):
        changed = tuple(replace(e, price=shocks.get(e.id, e.price + 100))
                        for e in events[n:])
        for label, suffix in (("cut", ()), ("shock", changed)):
            trial = replay(route, events[:n] + suffix)
            if trial.points[:n] != reference.points[:n]:
                raise ValueError(f"{route} {events[n-1].id}: {label} changed history")
