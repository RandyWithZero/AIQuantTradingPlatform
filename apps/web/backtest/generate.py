"""Render a local document from the fixed micro-129 replay. No market or file input."""

import argparse
import json
import os
from dataclasses import replace
from datetime import timedelta
from html import escape
from pathlib import Path

from backend.backtest import delisting
from backend.backtest.__main__ import money
from backend.backtest.micro import MARKETS, SAMPLE_SHA256, STRATEGY, replay, sample
from backend.backtest.recovery import correction, resume, save_after_buy


def utc(at):
    return at.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def project(result):
    end = result.points[-1]
    loss = result.drawdown
    return {
        "net": None if result.profit is None else money(result.profit),
        "fees": money(end.fees),
        "drawdown": None if loss is None else f"{loss:.3%}",
        "shares": end.shares,
        "marks": [money(result.initial)] + [
            None if p.equity is None else money(p.equity) for p in result.points[-2:]
        ],
        "fills": [
            dict(at=utc(t.at), signal=t.signal, quote=t.quote, quantity=t.shares,
                 side="buy" if t.shares > 0 else "sell",
                 price=money(t.price), fee=money(t.fee), cash=money(t.cash),
                 spread=money(t.spread), slippage=money(t.slippage))
            for t in result.trades
        ],
    }


def terminal_book(route, scenario, book, paths):
    row = paths["continuous"]
    if row != paths["resumed"]:
        raise ValueError(f"{route}/{scenario}/{book}: recovery mismatch")
    points = row["points"]
    if (len(points) != 4 or points[-1]["signal"] is not None
            or [p["trade"] is not None for p in points] != [False, False, True, False]):
        raise ValueError(f"{route}/{scenario}/{book}: unexpected delisting tape")
    buy = points[2]["trade"]
    return dict(
        book=book, initial=money(row["initial_minor"]), cash=money(row["cash_minor"]),
        shares=row["shares"], pending=row["pending_shares"], reason=row["reason"],
        credit=money(row["settlement_minor"]), equity=money(row["equity_minor"]),
        net=money(row["net_minor"]), fees=money(row["fees_minor"]),
        drawdown=row["drawdown"] if row["drawdown"] is not None else "NA",
        buyPrice=money(buy["price"]), quantity=buy["shares"],
        points=[dict(id=p["event"], at=p["at"], equity=money(p["equity"]), cash=money(p["cash"]),
                     shares=p["shares"], fees=money(p["fees"])) for p in points],
    )


def market(route):
    tape = sample(route)
    saved = save_after_buy(route, tape[:3])
    cutoff = tape[3].available
    change = correction(route)
    scenarios = {}
    for key, extra in (
        ("original", ()),
        ("corrected", (change,)),
        ("at-cutoff", (replace(change, available=cutoff),)),
        ("late", (replace(change, available=cutoff + timedelta(milliseconds=1)),)),
    ):
        events = tape + extra
        # Redeliver the buy quote twice, as in the upstream resume example.
        recovered = resume(route, saved, (tape[2], *events[2:]))
        continuous = replay(route, events)
        if recovered != continuous:
            raise ValueError(f"{route}/{key}: continuation differs from continuous replay")
        held = replay(route, events, benchmark=True)
        decision = recovered.points[3]
        scenarios[key] = {
            "available": utc(extra[0].available) if extra else None,
            "basis": [bar.id for bar in decision.basis],
            "strategy": project(recovered),
            "hold": project(held),
        }
        if key == "original":
            # Independent of the delisting records, including their two recovery paths.
            scenarios[key]["prefix"] = {
                book: [dict(id=p.event, at=utc(p.at), equity=money(p.equity), cash=money(p.cash),
                            shares=p.shares, fees=money(p.fees)) for p in run.points[:3]]
                for book, run in (("strategy", continuous), ("hold", held))
            }
    terminal = delisting.market(route)
    if terminal["currency"] != MARKETS[route].currency:
        raise ValueError(f"{route}: inconsistent settlement currency")
    for key in ("settled", "unknown"):
        row = terminal["scenarios"][key]
        scenarios[key] = dict(
            route=route, scenario=key, price=money(row["price_minor"]),
            comparison=money(row["comparison_minor"]),
            strategy=terminal_book(route, key, "strategy", row["strategy"]),
            hold=terminal_book(route, key, "hold", row["hold"]),
        )
    return dict(currency=MARKETS[route].currency, cutoff=utc(cutoff), scenarios=scenarios)


def document(routes):
    zh = json.loads(Path(__file__).with_name("messages.json").read_text(encoding="utf-8"))
    data = dict(source="micro-129-v1", digest=SAMPLE_SHA256, strategy=STRATEGY,
                markets={key: market(key) for key in routes})
    payload = json.dumps(data, ensure_ascii=True, allow_nan=False).replace("<", "\\u003c")
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'none'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>QuantLab · {escape(zh["Stock backtest"])}</title>
<link rel="stylesheet" href="app.css">
</head>
<body>
<div id="app">{escape(zh["Report not loaded"])}</div>
<script id="report" type="application/json">{payload}</script>
<script defer src="app.js"></script>
</body>
</html>
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--empty", action="store_true", help="show the not-run state without a replay")
    mode.add_argument("--market", choices=("US-S", "HK-S"), help="only include this market")
    args = parser.parse_args()
    required = dict(MODE="SIMULATOR", ACCOUNT_ID="A", LIVE_ENABLED="false", ALLOW_OPTIONS="false")
    if any(os.environ.get(k) != v for k, v in required.items()):
        parser.error("requires SIMULATOR/A with live trading and options off")
    routes = () if args.empty else (args.market,) if args.market else ("US-S", "HK-S")
    name = "empty" if args.empty else args.market or "index"
    path = Path(__file__).resolve().parents[1] / "dist" / "backtest" / (name + ".html")
    html = document(routes)
    with path.open("x", encoding="utf-8") as output:
        output.write(html)


if __name__ == "__main__":
    main()
