"""Emit a deterministic JSON Lines record of two fresh overnight-v1 replays."""

import json
import re
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

from .micro import INITIAL, MARKETS, SEED, STRATEGY
from .overnight import replay, schedule, stamp


BOOKS = {"strategy": False, "hold": True}
COST = 1


def canonical(value):
    return json.dumps(value, default=stamp, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return sha256(canonical(value).encode("utf-8")).hexdigest()


def input_hash(route, events):
    return digest({"route": route, "events": [asdict(e) for e in events]})


def manifest(inputs):
    root = Path(__file__).resolve().parent
    files = {name: sha256((root / name).read_bytes()).hexdigest()
             for name in ("micro.py", "overnight.py", "overnight_record.py")}
    return {
        "dataset": "overnight-v1", "scope": "SYNTHETIC_ONLY", "seed": SEED,
        "books": list(BOOKS), "attempts": 2, "strategy": STRATEGY,
        "parameters": {"closed_bars": 2, "long_if": "second > first", "long_shares": "market.size",
                       "otherwise_shares": 0, "reset_window": "new UTC date"},
        "initial_cash_minor": INITIAL, "initial_shares": 0,
        "benchmark": "buy market.size after first two closed bars and hold",
        "cost": {"multiple": COST, "half_spread_ticks": 1, "slippage_ticks": 1,
                 "fee_minor_per_fill": 100},
        "markets": {route: asdict(market) for route, market in MARKETS.items()},
        "inputs": {key: {"events": len(events), "first": stamp(events[0].source),
                         "last": stamp(events[-1].available), "sha256": input_hash(route, events)}
                   for key, (route, events) in inputs.items()},
        "files_sha256": files, "code_sha256": digest(files),
    }


def trace(route, events, book):
    result = replay(route, events, benchmark=BOOKS[book], cost=COST)
    return [{"event": p.event, "at": stamp(p.at), "signal": p.signal,
             "source_hash": p.source_hash, "reason": p.reason} for p in result.points]


def emit(**record):
    print(canonical(record), flush=True)


def verify(label, slots, present, rows, first):
    if len(rows) != len(slots):
        raise ValueError(f"{label}: incomplete trace")
    for i, (slot, row) in enumerate(zip(slots, rows, strict=True)):
        where = f"{label} at {slot.id}"
        if row["event"] != slot.id or row["at"] != stamp(slot.available):
            raise ValueError(f"{where}: wrong slot")
        if first is not None and canonical(first[i]) != canonical(row):
            raise ValueError(f"{where}: replay mismatch")
        if row["signal"] is not None and type(row["signal"]) is not int:
            raise ValueError(f"{where}: invalid signal")
        if slot.id in present:
            if row["reason"] is not None or not re.fullmatch("[0-9a-f]{64}", row["source_hash"] or ""):
                raise ValueError(f"{where}: missing evidence")
        elif (row["reason"], row["source_hash"], row["signal"]) != ("MISSING", None, None):
            raise ValueError(f"{where}: unexpected gap evidence")


def main():
    inputs = {}
    for route in MARKETS:
        tape = schedule(route)
        inputs[f"{route}/full"] = (route, tape)
        inputs[f"{route}/missing-open"] = (route, tape[:4] + tape[5:])
    plan = manifest(inputs)
    experiment = digest(plan)
    emit(kind="plan", experiment=experiment, manifest=plan)
    for key, (route, events) in inputs.items():
        slots = schedule(route)
        present = {e.id for e in events}
        for book in BOOKS:
            first = None
            for attempt in range(1, plan["attempts"] + 1):
                rows = trace(route, events, book)
                emit(kind="attempt", experiment=experiment, case=key, book=book,
                     attempt=attempt, trace_sha256=digest(rows), rows=rows)
                verify(f"{key}/{book} attempt {attempt}", slots, present, rows, first)
                first = rows
    emit(kind="match", experiment=experiment, pairs=len(inputs) * len(BOOKS))


if __name__ == "__main__":
    main()
