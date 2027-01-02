"""Export both overnight scenarios and their three synchronized cost tiers."""

import json
import os
from html import escape
from pathlib import Path

from backend.backtest.overnight import MARKETS, STRATEGY, money, replay, schedule, stamp
from backend.backtest.overnight_costs import summary

FIELDS = ("fills", "buy", "sell", "total", "turnover", "spread", "slippage", "fees", "net")


def project(route, tape, scenario, book, cost):
    result = replay(route, tape, benchmark=book == "hold", cost=cost)
    worst = result.worst
    return {
        "route": route, "scenario": scenario, "book": book, "cost": cost,
        **dict(zip(FIELDS, summary(result), strict=True)),
        "shares": result.points[-1].shares,
        "drawdown": "NA" if worst is None else f"{worst.rate:.6%}",
        "peak": stamp(worst.peak if worst else None),
        "trough": stamp(worst.trough if worst else None),
        "points": [
            dict(id=p.event, at=stamp(p.at), equity=money(p.equity), fees=money(p.fees))
            for p in result.points
        ],
    }


def market(route):
    slots = schedule(route)
    scenarios = {}
    for name, tape in (("full", slots), ("gap", slots[:4] + slots[5:])):
        tiers = {}
        for cost in (0, 1, 2):
            pair = {}
            for book in ("strategy", "hold"):
                view = project(route, tape, name, book, cost)
                if len(view["points"]) != 9 or any(
                    (p["id"], p["at"]) != (slot.id, stamp(slot.available))
                    for p, slot in zip(view["points"], slots, strict=True)
                ):
                    raise ValueError(f"{route}/{name}/{cost}/{book}: unexpected observation grid")
                pair[book] = view
            tiers[str(cost)] = pair
        scenarios[name] = tiers
    return dict(currency=MARKETS[route].currency, scenarios=scenarios)


def main():
    required = dict(MODE="SIMULATOR", ACCOUNT_ID="A", LIVE_ENABLED="false", ALLOW_OPTIONS="false")
    if any(os.environ.get(k) != v for k, v in required.items()):
        raise SystemExit("SIMULATOR/A with both switches off required")
    data = dict(source="overnight-v1", strategy=STRATEGY,
                markets={route: market(route) for route in ("US-S", "HK-S")})
    payload = json.dumps(data, ensure_ascii=True, allow_nan=False).replace("<", "\\u003c")
    here = Path(__file__).resolve().parent
    zh = json.loads((here / "messages.json").read_text(encoding="utf-8"))
    shared = json.loads((here.parent / "backtest/messages.json").read_text(encoding="utf-8"))
    html = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'none'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>QuantLab · {escape(zh["Overnight stock backtest"])}</title>
<link rel="stylesheet" href="app.css">
</head>
<body>
<div id="app">{escape(shared["Report not loaded"])}</div>
<script id="report" type="application/json">{payload}</script>
<script defer src="app.js"></script>
</body>
</html>
"""
    with (here.parent / "dist/overnight/index.html").open("x", encoding="utf-8") as out:
        out.write(html)


if __name__ == "__main__":
    main()
