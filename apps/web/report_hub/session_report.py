"""Project a single staged replay into the report hub. No shared backend imports."""

import json
import os
import sys
from pathlib import Path


def project(source, events, result):
    money = source.money
    points = []
    for event, p in zip(events, result.points, strict=True):
        if event.id != p.event:
            raise ValueError("replay order mismatch")
        points.append(dict(
            id=p.event, source=source.stamp(event.source), at=source.stamp(p.at),
            target=p.signal, fill=None if p.trade is None else f"{p.trade.shares:+d}@{money(p.trade.price)}",
            cash=money(p.cash), shares=p.shares, fees=money(p.fees),
            equity=money(p.equity), reason=p.reason,
        ))
    return dict(net=money(result.profit), fills=len(result.trades), points=points)


def half_day(route):
    from backend.backtest import half_day as source

    cases = [*source.PROBES, "no-slot"]
    if route == "HK-S":
        cases.append("afternoon")
    scenarios = {}
    for case in cases:
        events = source.tape(route, case)
        scenarios[case] = {
            book: project(source, events, source.replay(route, case, events, benchmark=book == "hold"))
            for book in ("strategy", "hold")
        }
    return dict(currency=source.MARKETS[route].currency, close=source.stamp(source.CLOSE[route]),
                scenarios=scenarios)


if __name__ == "__main__":
    required = dict(MODE="SIMULATOR", ACCOUNT_ID="A", LIVE_ENABLED="false", ALLOW_OPTIONS="false")
    if any(os.environ.get(key) != value for key, value in required.items()):
        raise SystemExit("offline simulator only")
    job = Path.cwd()
    sys.path.insert(0, str(job))
    build = {"half_day": half_day}[job.name]
    data = dict(source=job.name, markets={route: build(route) for route in ("US-S", "HK-S")})
    with (job / "report.json").open("x", encoding="utf-8") as out:
        out.write(json.dumps(data, allow_nan=False).replace("<", "\\u003c"))
