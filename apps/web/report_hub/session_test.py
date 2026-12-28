"""Compare each staged book with an independent call to its original replay."""

import json
import sys
import unittest
from pathlib import Path

JOB = Path.cwd()
sys.path.insert(0, str(JOB))


class Session(unittest.TestCase):
    def compare(self, source, events, result, book):
        money = source.money
        self.assertEqual(book["net"], money(result.profit))
        self.assertEqual(book["fills"], len(result.trades))
        for e, p, row in zip(events, result.points, book["points"], strict=True):
            self.assertEqual((row["id"], row["source"], row["at"], row["reason"]),
                             (p.event, source.stamp(e.source), source.stamp(p.at), p.reason))
            self.assertEqual((row["shares"], row["target"]), (p.shares, p.signal))
            self.assertEqual(row["fill"], None if not p.trade else f"{p.trade.shares:+d}@{money(p.trade.price)}")
            self.assertEqual([row[k] for k in ("cash", "fees", "equity")],
                             [money(p.cash), money(p.fees), money(p.equity)])

    def half_day(self, route, stock):
        from backend.backtest import half_day as source

        cases = {"before", "at", "after", "new-at", "new-after", "no-slot"}
        if route == "HK-S":
            cases.add("afternoon")
        self.assertEqual(stock["close"], source.stamp(source.CLOSE[route]))
        self.assertEqual(set(stock["scenarios"]), cases)
        for case, pair in stock["scenarios"].items():
            self.assertEqual(set(pair), {"strategy", "hold"})
            events = source.tape(route, case)
            for name, book in pair.items():
                result = source.replay(route, case, events, benchmark=name == "hold")
                self.compare(source, events, result, book)
                points = book["points"]
                self.assertIsNone(points[-1]["fill"])
                self.assertNotEqual(points[-1]["equity"], "NA")
                if case == "before":
                    self.assertIsNotNone(points[2]["fill"])
                    continue
                self.assertEqual((book["net"], book["fills"]), ("0.00", 0))
                self.assertTrue(all(p["fees"] == "0.00" and p["fill"] is None for p in points))
                if case != "no-slot":
                    self.assertEqual((points[2]["reason"], points[2]["equity"]), ("SESSION_CLOSED", "NA"))

    def test_books(self):
        report = json.loads((JOB / "report.json").read_bytes())
        self.assertEqual(report["source"], JOB.name)
        self.assertEqual(set(report["markets"]), {"US-S", "HK-S"})
        for route, currency in (("US-S", "USD"), ("HK-S", "HKD")):
            stock = report["markets"][route]
            self.assertEqual(stock["currency"], currency)
            self.half_day(route, stock)


if __name__ == "__main__":
    unittest.main(verbosity=2)
