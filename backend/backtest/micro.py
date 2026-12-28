"""Deterministic, synthetic, single-stock minute replay. All money is in cents."""

import csv
import json
from dataclasses import asdict, dataclass, replace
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
    revises: str | None = None  # original bar key, distinct from immutable id
    revision: int = 1

    def visible_by(self, cutoff):
        return max(self.source, self.received, self.available) <= cutoff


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
    fees: int
    source_hash: str | None


@dataclass(frozen=True)
class Replay:
    initial: int
    points: tuple[Point, ...]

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
    def drawdown(self):
        # Planned grid: initial value, last closed bar, terminal quote.
        peak = self.initial
        worst = Decimal(0)
        for p in self.points[-2:]:
            if p.equity is None:
                return None
            peak = max(peak, p.equity)
            worst = max(worst, Decimal(peak - p.equity) / peak)
        return worst


def invalid(event, slot, tick, *, at=None):
    if not event:
        return "MISSING"
    if not event.source <= event.received <= event.available:
        return "CLOCK_UNTRUSTED"
    if not event.visible_by(at or slot.available):
        return "NOT_VISIBLE"
    settlement = slot.kind == "B" and slot.id in ("U4", "H4") and event.kind == "D"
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


def bar_at(key, events, at):
    """Resolve one bar at this decision, irrespective of input order."""
    versions = {}
    for e in events:
        if (e.revises or e.id) != key or e.kind != "B":
            continue
        if not e.visible_by(at):
            continue
        if e.revision in versions and versions[e.revision] != e:
            raise ValueError("conflicting bar revision")
        versions[e.revision] = e
    if not versions:
        return None
    if len(versions) != max(versions):
        raise ValueError("incomplete bar history")
    return versions[max(versions)]


def _encode(value):
    return json.dumps(value, default=datetime.isoformat, sort_keys=True,
                      separators=(",", ":")).encode()


def _source_hash(route, slot, inputs):
    # Keep the full tape, future versions and restart count out of this digest.
    data = [STRATEGY, route, asdict(MARKETS[route]), slot.id, slot.available,
            [asdict(e) for e in inputs]]
    return sha256(_encode(data)).hexdigest()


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


def _index(slots, events):
    known = {s.id: s for s in slots}
    by_id = {}
    for e in events:
        if e.id in by_id and by_id[e.id] != e:
            raise ValueError("conflicting event id")
        if e.revises is None:
            if e.id not in known or e.revision != 1:
                raise ValueError("unknown event")
        elif (e.id in known or e.revises not in known or known[e.revises].kind != "B"
              or e.kind != "B" or type(e.revision) is not int or e.revision < 2):
            raise ValueError("invalid bar revision")
        by_id[e.id] = e
    return by_id


def replay(route, events, *, benchmark=False, cost=1, initial=INITIAL):
    """One predeclared quote opportunity per decision, no carry to later slots."""
    return _run(route, events, benchmark, cost, initial)


def _run(route, events, benchmark, cost, initial, *, prefix=(), stop_at_buy=False,
         slots=None, quote_check=None):
    market = MARKETS[route]
    if type(cost) is not int or cost not in (0, 1, 2) or type(initial) is not int or initial <= 0:
        raise ValueError("invalid experiment")
    if slots is None:
        slots = sample(route)
    by_id = _index(slots, events)
    cash, shares, fees = initial, 0, 0
    target = None
    pending = None
    previous = None
    points = list(prefix)
    if prefix:
        # A successful buy has settled its target and closed the quote window.
        buy = prefix[-1]
        cash, shares, fees = buy.cash, buy.shares, buy.fees
        target = shares
        previous = slots[1]
    stop = 3 if stop_at_buy else len(slots)
    for slot in slots[len(prefix):stop]:
        # Both synthetic equity sessions fit inside their UTC date. A new
        # session needs fresh bars, but its cash, position and fees carry over.
        if points and slot.available.date() != points[-1].at.date():
            previous = pending = None
        event = by_id.get(slot.id)
        if slot.kind == "B" and event and event.kind == "B":
            event = bar_at(slot.id, by_id.values(), slot.available) or event
        mark_error = reason = invalid(event, slot, market.tick)
        if not reason and slot.kind == "Q" and quote_check is not None:
            mark_error = reason = quote_check(route, event, slot.available)
        signal = trade = None
        basis = ()
        if event and event.kind == "D" and reason in (None, "SETTLEMENT_UNKNOWN"):
            # Terminal distribution, never a sale. Preserve unresolved shares.
            if not reason:
                cash += shares * event.price
                shares = 0
            points.append(Point(slot.id, slot.available, None, (), None, reason,
                                cash, shares, None if reason else cash, fees,
                                _source_hash(route, slot, [event])))
            break
        if slot.kind == "B":
            if reason:
                previous = None
            else:
                basis = (event,)
                if previous:
                    prior = bar_at(previous.id, by_id.values(), slot.available)
                    reason = invalid(prior, previous, market.tick, at=slot.available)
                    if not reason:
                        basis = (prior, event)
                previous = slot
                if len(basis) == 2:
                    # b > (a + b) / 2 iff b > a. No floating point.
                    desired = market.size if benchmark or basis[1].price > basis[0].price else 0
                    if desired != target:
                        signal = target = desired
                        pending = slot if target != shares else None
        elif pending is not None:
            if not reason:
                trade, reason = estimate(pending, event, slot.available, target - shares,
                                         cash, market.tick, cost)
                if trade:
                    cash, shares = trade.cash, target
                    fees += trade.fee
            pending = None
        # A failed execution can still have a valid mark (e.g. insufficient depth).
        equity = None if mark_error else cash + shares * event.price
        digest = None if mark_error else _source_hash(route, slot, basis or (event,))
        points.append(Point(slot.id, slot.available, signal, basis, trade, reason,
                            cash, shares, equity, fees, digest))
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
