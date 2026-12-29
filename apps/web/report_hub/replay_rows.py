"""Capture the three real paths in one isolated interpreter, in minor units."""

import os
import sys
from dataclasses import asdict
from pathlib import Path


def rows(result):
    return [asdict(p) for p in result.points]


def fresh(record, route, events, book):
    # #46 trace projects away the ledger. Observe the *same* replay once,
    # without a second run, a substitute result or changes to upstream files.
    original = record.replay
    calls = []

    def observe(key, tape, *, benchmark, cost):
        if (key != route or tape is not events or benchmark is not record.BOOKS[book]
                or cost != 1 or calls):
            raise ValueError("unexpected fresh replay")
        result = original(key, tape, benchmark=benchmark, cost=cost)
        calls.append(result)
        return result

    record.replay = observe
    try:
        trace = record.trace(route, events, book)
    finally:
        record.replay = original
    [result] = calls
    points = rows(result)
    projection = [{k: p[k] for k in ("event", "at", "signal", "source_hash", "reason")} for p in points]
    if record.canonical(trace) != record.canonical(projection):
        raise ValueError("trace and ledger disagree")
    return points


def main():
    required = dict(MODE="SIMULATOR", ACCOUNT_ID="A", LIVE_ENABLED="false", ALLOW_OPTIONS="false")
    if any(os.environ.get(k) != v for k, v in required.items()):
        raise SystemExit("requires SIMULATOR/A with both switches off")
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "overnight"))
    from backend.backtest import overnight_record as record, overnight_recovery as recovery

    inputs = {}
    for route in ("US-S", "HK-S"):
        tape = record.schedule(route)
        inputs[route + "/full"] = (route, tape)
        inputs[route + "/missing-open"] = (route, tape[:4] + tape[5:])
    plan = record.manifest(inputs)
    groups = {}
    for key, (route, events) in inputs.items():
        slots = recovery.schedule(route)
        if slots[:4] != events[:4] or record.COST != 1 or record.BOOKS != recovery.BOOKS:
            raise ValueError("different close inputs")
        checkpoint = recovery.save_close(route, cost=1)
        resumed = recovery.resume(route, checkpoint, events[4:], cost=1)
        for book in record.BOOKS:
            groups[key + "/" + book] = dict(
                input=record.input_hash(route, events),
                first=fresh(record, route, events, book),
                second=fresh(record, route, events, book),
                resumed=rows(resumed[book]) if book in resumed else None,
            )
    print(record.canonical(dict(plan=plan, groups=groups)))


if __name__ == "__main__":
    main()
