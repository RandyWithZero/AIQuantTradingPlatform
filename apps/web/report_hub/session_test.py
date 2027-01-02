"""Compare each staged book with an independent call to its original replay."""

import json
import sys
import unittest
from dataclasses import replace
from datetime import timedelta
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

    def split(self, route, stock):
        from backend.backtest import split as source

        events = source.tape(route)
        notice = source.announcement(route)
        late = replace(notice, available=notice.effective + timedelta(milliseconds=1))
        cases = {"confirmed": [notice], "late": [late], "missing": []}
        self.assertEqual(set(stock["scenarios"]), set(cases))
        for case, notices in cases.items():
            pair = stock["scenarios"][case]
            self.assertEqual(set(pair), {"strategy", "hold"})
            for name, book in pair.items():
                result = source.replay(route, events, notices, benchmark=name == "hold")
                self.compare(source, events, result, book)
                rows = book["points"]
                for p, row in zip(result.points, rows, strict=True):
                    self.assertEqual(row["raw"], source.money(p.raw))
                    self.assertEqual(row["unitCost"], source.money(p.unit_cost))
                    self.assertEqual(row["research"], list(map(source.money, p.research)))
                    self.assertEqual(row["notice"], p.notice.event_id if p.notice else None)
                    self.assertIs(row["adjusted"], p.adjusted_now)
                changes = [i for i, row in enumerate(rows) if row["adjusted"]]
                self.assertEqual(changes, {"confirmed": [4], "late": [5], "missing": []}[case])
                if case != "confirmed":
                    self.assertEqual((rows[4]["equity"], rows[4]["reason"]), ("NA", "SPLIT_UNCONFIRMED"))
                if case == "missing":
                    self.assertEqual(book["net"], "NA")
                    self.assertTrue(all(p["equity"] == "NA" and p["shares"] == rows[3]["shares"]
                                        for p in rows[4:]))
                    continue
                after = rows[changes[0]]
                self.assertEqual((after["shares"], after["cash"], after["fees"]),
                                 (2 * rows[3]["shares"], rows[3]["cash"], rows[3]["fees"]))
                self.assertEqual(rows[5]["target"], 0 if name == "strategy" else None)
                self.assertNotEqual(book["net"], "NA")

    def test_books(self):
        report = json.loads((JOB / "report.json").read_bytes())
        self.assertEqual(report["source"], JOB.name)
        self.assertEqual(set(report["markets"]), {"US-S", "HK-S"})
        for route, currency in (("US-S", "USD"), ("HK-S", "HKD")):
            stock = report["markets"][route]
            self.assertEqual(stock["currency"], currency)
            for case, pair in stock["scenarios"].items():
                for name, book in pair.items():
                    self.assertEqual((book["route"], book["scenario"], book["book"]), (route, case, name))
            {"half_day": self.half_day, "split": self.split}[JOB.name](route, stock)


if __name__ == "__main__":
    unittest.main(verbosity=2)
