"""Buy-boundary snapshot and late-bar demonstration for the two fixed tapes."""

import json
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from hashlib import sha256

from .micro import (
    INITIAL, MARKETS, SEED, STRATEGY, Event, Point, Trade, _encode, _index,
    _run, bar_at, replay, sample,
)


def _config(route, benchmark, cost, initial):
    return ["micro-129-v1/buy-v1", STRATEGY, SEED, route, asdict(MARKETS[route]),
            benchmark, cost, initial]


def save_after_buy(route, events, *, benchmark=False, cost=1, initial=INITIAL):
    """Commit only the first three slots. Never evaluate either remaining slot."""
    slots = sample(route)
    history = _index(slots, events)
    prefix = _run(route, history.values(), benchmark, cost, initial, stop_at_buy=True)
    buy = prefix.points[-1]
    if not buy.trade or buy.trade.shares <= 0:
        raise ValueError("no completed buy")
    visible = [asdict(e) for e in sorted(history.values(), key=lambda e: e.id)
               if e.visible_by(buy.at)]
    state = dict(config=_config(route, benchmark, cost, initial), cursor=buy.event,
                 history=visible, points=[asdict(p) for p in prefix.points])
    return _encode([sha256(_encode(state)).hexdigest(), state])


def _event(row):
    return Event(**{k: datetime.fromisoformat(v) if k in ("source", "received", "available")
                    else v for k, v in row.items()})


def _point(row):
    trade = row["trade"]
    if trade:
        trade = Trade(**{**trade, "at": datetime.fromisoformat(trade["at"])})
    return Point(**{**row, "at": datetime.fromisoformat(row["at"]), "trade": trade,
                    "basis": tuple(_event(e) for e in row["basis"])})


def resume(route, checkpoint, events, *, benchmark=False, cost=1, initial=INITIAL):
    """Continue at slot four. Accept the suffix alone or redelivery of known input."""
    digest, state = json.loads(checkpoint)
    if digest != sha256(_encode(state)).hexdigest():
        raise ValueError("checkpoint checksum mismatch")
    if state["config"] != _config(route, benchmark, cost, initial):
        raise ValueError("different experiment")
    slots = sample(route)
    prefix = tuple(_point(p) for p in state["points"])
    if ([(p.event, p.at) for p in prefix] != [(s.id, s.available) for s in slots[:3]]
            or state["cursor"] != slots[2].id):
        raise ValueError("invalid buy boundary")
    buy = prefix[-1]
    if (not buy.trade or buy.trade.quote != buy.event or buy.trade.signal != prefix[1].event
            or buy.trade.shares != buy.shares or buy.shares != MARKETS[route].size
            or buy.fees != buy.trade.fee):
        raise ValueError("inconsistent buy state")
    # The one recorded fill already includes spread and slippage in its price.
    expected_cash = initial - buy.trade.shares * buy.trade.price - buy.trade.fee
    if buy.cash != expected_cash or buy.trade.cash != expected_cash:
        raise ValueError("inconsistent buy cash")
    saved = _index(slots, (_event(row) for row in state["history"]))
    if not all(p.event in saved for p in prefix):
        raise ValueError("incomplete checkpoint")
    history = _index(slots, (*saved.values(), *events))
    for key in history.keys() - saved.keys():
        e = history[key]
        if e.visible_by(buy.at):
            raise ValueError("new input inside committed prefix")
    return _run(route, history.values(), benchmark, cost, initial, prefix=prefix)


def correction(route):
    """Same second bar, new immutable ID, received and released after the buy."""
    _, second, buy, *_ = sample(route)
    return replace(second, id=second.id + "r2", revises=second.id, revision=2,
                   price=9800 if route == "US-S" else 990,
                   received=buy.source + timedelta(seconds=1),
                   available=buy.source + timedelta(seconds=2))


def main():
    for route in MARKETS:
        tape = sample(route)
        original = replay(route, tape)
        snapshot = save_after_buy(route, tape[:3])
        change = correction(route)
        decision = tape[3].available
        ms = timedelta(milliseconds=1)
        for at, expected in ((change.received, tape[1]), (change.available - ms, tape[1]),
                             (change.available, change)):
            selected = bar_at(tape[1].id, (*tape, change), at)
            if selected != expected:
                raise ValueError(f"{route} {at}: revision visibility mismatch")
            print(route, at.isoformat(), "visible", selected.id, selected.price)
        for label, extra in (
            ("original", ()),
            ("corrected", (change,)),
            ("at-cutoff", (replace(change, available=decision),)),
            ("late", (replace(change, available=decision + ms),)),
        ):
            continuous = replay(route, tape + extra)
            recovered = resume(route, snapshot, (tape[2], *tape[2:], *extra))
            if recovered != continuous or recovered.points[:3] != original.points[:3]:
                raise ValueError(f"{route} {label}: replay mismatch")
            fourth, end = recovered.points[-2:]
            print(route, label, "basis", [e.id for e in fourth.basis],
                  "fills", len(recovered.trades), "cash_minor", end.cash,
                  "shares", end.shares, "fees_minor", end.fees, "resume OK")
            for point in recovered.points:
                print(point.event, "signal", point.signal, "source", point.source_hash,
                      "trade", point.trade, "cash_minor", point.cash,
                      "shares", point.shares, "fees_minor", point.fees)


if __name__ == "__main__":
    main()
