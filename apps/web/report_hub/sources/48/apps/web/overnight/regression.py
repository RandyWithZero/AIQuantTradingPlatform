"""Compare the generated file to independent calls to the pinned replay."""

import json
import unittest
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

from backend.backtest.overnight import money, replay, schedule, stamp
from backend.backtest.overnight_costs import summary


class OvernightReport(unittest.TestCase):
    def test_both_views_against_replay(self):
        path = Path(__file__).resolve().parents[1] / "dist/overnight/index.html"
        html = path.read_text(encoding="utf-8")
        raw = html.split('<script id="report" type="application/json">')[1].split("</script>")[0]
        markets = json.loads(raw)["markets"]
        self.assertEqual(list(markets), ["US-S", "HK-S"])
        for route, currency in (("US-S", "USD"), ("HK-S", "HKD")):
            tape = schedule(route)
            self.assertEqual(markets[route]["currency"], currency)
            for key, hold in (("strategy", False), ("hold", True)):
                for cost in (0, 1, 2):
                    for mode in ("full", "gap"):
                        with self.subTest(route=route, leg=key, mode=mode, cost=cost):
                            self.check_view(markets[route], route, tape, key, hold, mode, cost)

    def check_view(self, market, route, tape, key, hold, mode, cost):
        events = tuple(e for e in tape if mode == "full" or e.id != route[0]+"5")
        ref = replay(route, events, benchmark=hold, cost=cost)
        view = market["scenarios"][mode][str(cost)][key]
        self.assertEqual((view["route"], view["scenario"], view["cost"], view["book"]),
                         (route, mode, cost, key))
        actual = tuple(view[field] for field in (
            "fills", "buy", "sell", "total", "turnover", "spread", "slippage", "fees", "net"
        ))
        self.assertEqual(actual, summary(ref))
        if cost == 0:
            self.assertEqual(actual[5:8], ("0.00", "0.00", "0.00"))
        if hold:
            self.assertEqual(view["sell"], "0.00")
        self.assertEqual(len(view["points"]), 9)
        for row, p in zip(view["points"], ref.points, strict=True):
            self.assertEqual(row, dict(id=p.event, at=stamp(p.at),
                                       equity=money(p.equity), fees=money(p.fees)))
        self.assertIsNotNone(ref.profit)
        self.assertEqual(view["net"], money(ref.profit))
        self.assertEqual(view["shares"], ref.points[-1].shares)
        self.assertEqual(view["fees"], money(ref.points[-1].fees))
        extremes = (view["drawdown"], view["peak"], view["trough"])
        if mode == "gap":
            self.assertEqual(view["points"][4]["equity"], "NA")
            self.assertEqual(extremes, ("NA", "NA", "NA"))
            full = market["scenarios"]["full"][str(cost)][key]
            self.assertEqual(view["points"][5:], full["points"][5:])
            self.assertEqual(view["net"], full["net"])
        else:
            self.assertEqual(extremes, (f"{ref.drawdown:.6%}",
                                        stamp(tape[3].available), stamp(tape[4].available)))

    def check_exit(self, reason):
        for route in ("US-S", "HK-S"):
            with self.subTest(route=route, reason=reason):
                tape = schedule(route)
                exit_quote = tape[7]
                normal = replay(route, tape)
                buy, sale = normal.trades
                self.assertGreater(buy.shares, 0)
                self.assertEqual((sale.quote, sale.shares), (exit_quote.id, -buy.shares))
                self.assertEqual(normal.points[7].trade, sale)
                self.assertGreater(normal.points[7].fees, normal.points[6].fees)
                bad = (replace(exit_quote, price=None) if reason == "INVALID_PRICE"
                       else replace(exit_quote, available=exit_quote.available + timedelta(milliseconds=1)))
                actual = replay(route, (*tape[:7], bad, tape[8]))
                self.assertEqual(actual.points[:7], normal.points[:7])
                decision, rejected, later = actual.points[6:]
                self.assertEqual(decision.signal, 0)
                self.assertEqual(rejected.reason, reason)
                self.assertIsNone(rejected.equity)
                self.assertIsNone(rejected.source_hash)
                self.assertIsNone(actual.worst)
                self.assertIsNone(actual.drawdown)
                self.assertEqual(actual.trades, [buy])
                for point in (decision, rejected, later):
                    self.assertIsNone(point.trade)
                    self.assertEqual((point.shares, point.cash, point.fees),
                                     (buy.shares, buy.cash, buy.fee))
                self.assertEqual(later.event, tape[8].id)
                self.assertIsNone(later.reason)
                self.assertIsNotNone(later.equity)
                self.assertIsNotNone(actual.profit)
                held = replay(route, tape, benchmark=True)
                self.assertEqual(later.equity, held.points[-1].equity)
                self.assertEqual(actual.profit, held.profit)

    def test_one_millisecond_late_sale_does_not_retry_or_charge(self):
        self.check_exit("NOT_VISIBLE")

    def test_null_sale_price_does_not_retry_or_charge(self):
        self.check_exit("INVALID_PRICE")
