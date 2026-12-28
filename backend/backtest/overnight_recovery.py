"""Save Friday's two synthetic books together and resume at Monday's first slot."""

import argparse
import json
import sys
from dataclasses import asdict
from datetime import datetime
from hashlib import sha256

from .micro import INITIAL, MARKETS, SEED, STRATEGY, _encode, _index, _run, _source_hash
from .overnight import Overnight, maximum, money, replay, schedule, stamp
from .recovery import _point


BOOKS = {"strategy": False, "hold": True}
# Synthetic clock: one millisecond after the session closes, not a tenth mark.
SAVED_AT = {
    "US-S": "2026-03-06T21:00:00.001Z",
    "HK-S": "2026-03-06T08:00:00.001Z",
}


def _header(route, cost):
    if type(cost) is not int or cost not in (0, 1, 2):
        raise ValueError("invalid cost")
    return dict(version="overnight-v1/close-v1", route=route, market=asdict(MARKETS[route]),
                strategy=STRATEGY, seed=SEED, initial=INITIAL, cost=cost,
                cursor=schedule(route)[3].id, saved_at=SAVED_AT[route])


def save_close(route, *, cost=1):
    """Only the four fixed day-one slots are passed to the replay engine."""
    header = _header(route, cost)
    friday = schedule(route)[:4]
    books = {}
    for name, hold in BOOKS.items():
        result = _run(route, friday, hold, cost, INITIAL, slots=friday)
        books[name] = [asdict(p) for p in result.points]
    state = dict(header=header, books=books)
    return _encode([sha256(_encode(state)).hexdigest(), state])


def _require_ints(record, *fields):
    # Equality alone accepts 10.0 as 10 and False as 0.
    if not isinstance(record, dict) or any(type(record.get(k)) is not int for k in fields):
        raise ValueError("invalid session integer")


def _checked_point(row):
    """Check raw JSON numbers before decoding a fully marked Friday point."""
    _require_ints(row, "cash", "shares", "fees", "equity")
    if row["signal"] is not None:
        _require_ints(row, "signal")
    if row["trade"] is not None:
        _require_ints(row["trade"], "shares", "price", "spread", "slippage", "fee", "cash")
    for event in row["basis"]:
        _require_ints(event, "price", "depth", "revision")
    return _point(row)


def _validate(route, cost, points):
    """Check the fixed purchase and last mark without estimating another fill."""
    friday = schedule(route)[:4]
    if len(points) != len(friday):
        raise ValueError("incomplete session")
    size = MARKETS[route].size
    trade = points[2].trade
    if (not trade or trade.signal != friday[1].id or trade.quote != friday[2].id
            or trade.at != friday[2].available or trade.shares != size):
        raise ValueError("invalid purchase")
    impact = MARKETS[route].tick * cost
    if (trade.spread != size * impact or trade.slippage != size * impact
            or trade.fee != cost * 100
            or size * (trade.price - friday[2].price) != trade.spread + trade.slippage):
        raise ValueError("invalid purchase costs")
    cash = INITIAL - trade.price * size - trade.fee
    if trade.cash != cash:
        raise ValueError("invalid purchase cash")
    for i, (point, slot) in enumerate(zip(points, friday, strict=True)):
        basis = friday[:i + 1] if i < 2 else ()
        if (point.event != slot.id or point.at != slot.available or point.reason is not None
                or point.basis != basis or point.source_hash != _source_hash(route, slot, basis or (slot,))):
            raise ValueError("invalid session evidence")
        if point.signal != (size if i == 1 else None) or (i != 2 and point.trade is not None):
            raise ValueError("unexpected signal or fill")
        balance, shares, fees = (cash, size, trade.fee) if i >= 2 else (INITIAL, 0, 0)
        if (point.cash, point.shares, point.fees, point.equity) != (
                balance, shares, fees, balance + shares * slot.price):
            raise ValueError("invalid session balances")


def resume(route, checkpoint, events, *, cost=1):
    """Validate both books before reading the suffix. Never reprocess Friday."""
    digest, state = json.loads(checkpoint)
    if digest != sha256(_encode(state)).hexdigest():
        raise ValueError("checkpoint checksum mismatch")
    if state["header"] != _header(route, cost) or state["books"].keys() != BOOKS.keys():
        raise ValueError("wrong session or experiment")
    prefixes = {}
    for name in BOOKS:
        points = tuple(_checked_point(row) for row in state["books"][name])
        _validate(route, cost, points)
        prefixes[name] = points

    slots = schedule(route)
    # The pinned first four inputs were verified against the restored evidence.
    # Exact redeliveries are harmless, conflicting IDs fail in the shared index.
    history = _index(slots, (*slots[:4], *events))
    cutoff = datetime.fromisoformat(SAVED_AT[route])
    committed = {s.id for s in slots[:4]}
    for key, event in history.items():
        if key not in committed and (event.revises in committed or event.visible_by(cutoff)):
            raise ValueError("cannot backfill a closed session")

    results = {}
    for name, hold in BOOKS.items():
        result = _run(route, history.values(), hold, cost, INITIAL,
                      prefix=prefixes[name], slots=slots)
        results[name] = Overnight(result.initial, result.points)
    return results


def compare(route, name, result, reference):
    """Check every point and the running peak/trough pair, including NA."""
    if len(result.points) != len(schedule(route)) or len(result.points) != len(reference.points):
        raise ValueError(f"{route} {name} incomplete replay")
    for i, (actual, expected) in enumerate(zip(result.points, reference.points, strict=True), 1):
        if (actual != expected or maximum(result.initial, result.points[:i])
                != maximum(reference.initial, reference.points[:i])):
            raise ValueError(f"{route} {name} mismatch at point {i}")
    if (result.trades, result.profit, result.worst) != (
            reference.trades, reference.profit, reference.worst):
        raise ValueError(f"{route} {name} summary mismatch")


def report(route, checkpoint, missing_open, *, check=False):
    tape = schedule(route)
    monday = tape[5:] if missing_open else tape[4:]
    results = resume(route, checkpoint, monday)
    scenario = "missing-open" if missing_open else "normal"
    print(route, MARKETS[route].currency, scenario, "saved_at", SAVED_AT[route])
    for name, result in results.items():
        if check:
            continuous = replay(route, tape[:4] + monday, benchmark=BOOKS[name])
            compare(route, name, result, continuous)
        status = f"{len(result.points)}/{len(tape)} match" if check else "resumed"
        print(name, status, "net", money(result.profit))
        for p in result.points:
            fill = "-" if not p.trade else f"{p.trade.shares:+d}@{money(p.trade.price)}"
            print(p.event, stamp(p.at), "signal", "-" if p.signal is None else p.signal,
                  "fill", fill, "cash", money(p.cash), "shares", p.shares,
                  "fees", money(p.fees), "equity", money(p.equity),
                  "source", p.source_hash or "NA", p.reason or "OK")
        worst = result.worst
        if worst is None:
            print("max_drawdown=NA peak=NA trough=NA")
        else:
            print(f"max_drawdown={worst.rate:.6%} peak={stamp(worst.peak)} "
                  f"trough={stamp(worst.trough)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--save", choices=MARKETS, help="write one JSON checkpoint to stdout")
    actions.add_argument("--resume", choices=MARKETS, help="read one JSON checkpoint from stdin")
    parser.add_argument("--missing-open", action="store_true", help="omit point 5 on resume")
    args = parser.parse_args()
    if args.missing_open and not args.resume:
        parser.error("--missing-open requires --resume")
    if args.save:
        print(save_close(args.save).decode())
    elif args.resume:
        report(args.resume, sys.stdin.buffer.read(), args.missing_open)
    else:
        for route in MARKETS:
            checkpoint = save_close(route)
            for missing in (False, True):
                report(route, checkpoint, missing, check=True)


if __name__ == "__main__":
    main()
