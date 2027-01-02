"""Project a single staged replay into the report hub. No shared backend imports."""

import json
import os
import sys
from dataclasses import replace
from pathlib import Path


def project(source, events, result, route, case, book):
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
    return dict(route=route, scenario=case, book=book, net=money(result.profit),
                fills=len(result.trades), points=points)


def half_day(route):
    from backend.backtest import half_day as source

    cases = [*source.PROBES, "no-slot"]
    if route == "HK-S":
        cases.append("afternoon")
    scenarios = {}
    for case in cases:
        events = source.tape(route, case)
        pair = {}
        for book in ("strategy", "hold"):
            result = source.replay(route, case, events, benchmark=book == "hold")
            pair[book] = project(source, events, result, route, case, book)
        scenarios[case] = pair
    return dict(currency=source.MARKETS[route].currency, close=source.stamp(source.CLOSE[route]),
                scenarios=scenarios)


def split(route):
    from backend.backtest import split as source

    events = source.tape(route)
    notice = source.announcement(route)
    cases = {"confirmed": [notice], "late": [replace(notice, available=notice.effective + source.MS)],
             "missing": []}
    scenarios = {}
    for case, notices in cases.items():
        pair = {}
        for book in ("strategy", "hold"):
            result = source.replay(route, events, notices, benchmark=book == "hold")
            pair[book] = project(source, events, result, route, case, book)
            for row, p in zip(pair[book]["points"], result.points, strict=True):
                row.update(raw=source.money(p.raw), unitCost=source.money(p.unit_cost),
                           research=[source.money(price) for price in p.research],
                           notice=p.notice.event_id if p.notice else None, adjusted=p.adjusted_now)
        scenarios[case] = pair
    return dict(currency=source.MARKETS[route].currency, scenarios=scenarios)


if __name__ == "__main__":
    required = dict(MODE="SIMULATOR", ACCOUNT_ID="A", LIVE_ENABLED="false", ALLOW_OPTIONS="false")
    if any(os.environ.get(key) != value for key, value in required.items()):
        raise SystemExit("offline simulator only")
    job = Path.cwd()
    sys.path.insert(0, str(job))
    build = {"half_day": half_day, "split": split}[job.name]
    data = dict(source=job.name, markets={route: build(route) for route in ("US-S", "HK-S")})
    with (job / "report.json").open("x", encoding="utf-8") as out:
        out.write(json.dumps(data, allow_nan=False).replace("<", "\\u003c"))
