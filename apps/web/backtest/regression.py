"""Explicit opt-in checks against the synthetic experiment's worked example."""

import json
import unittest

from .generate import document


def payload(*routes):
    html = document(routes)
    return json.loads(html.split('<script id="report" type="application/json">')[1].split("</script>")[0])


class ReportTests(unittest.TestCase):
    def test_default_document_copy(self):
        html = document(())
        self.assertIn('<html lang="zh-CN">', html)
        self.assertIn('<title>QuantLab · 股票回测</title>', html)
        self.assertIn('<div id="app">报告尚未加载</div>', html)

    def test_original(self):
        report = payload("US-S", "HK-S")
        self.assertEqual(report["digest"], "a876ffa091c40ae4b65671626c022a8359b2fee79f548aa0a496a29db8e4cfd2")
        for route, currency, net, hold, drawdown, close, fills in (
            ("US-S", "USD", "17.60", "18.80", "0.212%", "9978.80", [
                ("U2", "U3", "2026-03-06T14:32:01.002Z", 10, "101.02", "8988.80"),
                ("U4", "U5", "2026-03-06T14:33:01.002Z", -10, "102.98", "10017.60"),
            ]),
            ("HK-S", "HKD", "78.00", "89.00", "0.160%", "9984.00", [
                ("H2", "H3", "2026-01-05T05:00:01.002Z", 100, "10.10", "8989.00"),
                ("H4", "H5", "2026-01-05T05:01:01.002Z", -100, "10.90", "10078.00"),
            ]),
        ):
            market = report["markets"][route]
            self.assertEqual(market["currency"], currency)
            base = market["scenarios"]["original"]
            result = base["strategy"]
            self.assertEqual(result["marks"], ["10000.00", close, fills[-1][-1]])
            self.assertEqual((result["net"], result["drawdown"], result["fees"], result["shares"]),
                             (net, drawdown, "2.00", 0))
            self.assertEqual([(f["signal"], f["quote"], f["at"], f["quantity"], f["price"], f["cash"])
                              for f in result["fills"]], fills)
            self.assertEqual([f["fee"] for f in result["fills"]], ["1.00", "1.00"])
            self.assertEqual(base["hold"]["net"], hold)
            self.assertEqual(base["hold"]["fills"], result["fills"][:1])

    def test_revision_boundary(self):
        for route, prefix, shares, close, end, net, drawdown in (
            ("US-S", "U", 10, "9978.80", "10018.80", "18.80", "0.212%"),
            ("HK-S", "H", 100, "9984.00", "10089.00", "89.00", "0.160%"),
        ):
            market = payload(route)["markets"][route]
            cases = market["scenarios"]
            self.assertEqual(cases["at-cutoff"]["available"], market["cutoff"])
            self.assertEqual(cases["late"]["available"], market["cutoff"].replace(".002Z", ".003Z"))
            self.assertEqual(cases["late"]["basis"], [prefix+"2", prefix+"4"])
            self.assertEqual(cases["late"]["strategy"], cases["original"]["strategy"])
            for key in ("corrected", "at-cutoff"):
                self.assertEqual(cases[key]["basis"], [prefix+"2r2", prefix+"4"])
                result = cases[key]["strategy"]
                self.assertEqual(result["fills"], cases["original"]["strategy"]["fills"][:1])
                self.assertEqual((result["shares"], result["fees"]), (shares, "1.00"))
                self.assertEqual(result["marks"], ["10000.00", close, end])
                self.assertEqual((result["net"], result["drawdown"]), (net, drawdown))
                self.assertEqual(result, cases[key]["hold"])

    def test_no_fabricated_markets(self):
        self.assertEqual(payload()["markets"], {})
        for route in ("US-S", "HK-S"):
            self.assertEqual(list(payload(route)["markets"]), [route])
