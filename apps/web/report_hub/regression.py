"""Check the full build against the three originals, without another replay."""

import json
import re
import unittest
from hashlib import sha256

from .assemble import COSTS, ROOT, VIEWS, WEB, collect, component, document


def slots(page):
    pairs = re.findall(r'<script type="application/json" id="(\w+)">([^<]*)</script>', page)
    if len(pairs) != len(dict(pairs)):
        raise ValueError("duplicate slot")
    return dict(pairs)


class Navigation(unittest.TestCase):
    def test_navigation_words(self):
        home = WEB / "report_hub"
        rows = (home / "messages.tsv").read_text(encoding="utf-8").splitlines()
        self.assertEqual(rows[0].split(), ["pages", "component", "state", "shot", "en-key", "zh-CN"])
        expected = {}
        for row in rows[1:]:
            page, widget, state, shot, key, value = row.split("\t")
            self.assertTrue(all(s.strip() for s in (page, widget, state, shot, key, value)))
            self.assertNotIn(key, expected)
            expected[key] = value
        self.assertEqual(json.loads((home / "messages.json").read_text(encoding="utf-8")), expected)

    def test_exact_originals_and_separate_grids(self):
        data = slots((WEB / "dist/index.html").read_text(encoding="utf-8"))
        plan = json.loads(data.pop("plan"))
        self.assertEqual(set(plan), set(VIEWS))
        self.assertEqual(set(data), set(VIEWS))
        for name, payload in data.items():
            path = ROOT / name / "apps/web/dist" / name / "index.html"
            html = path.read_text(encoding="utf-8")
            [original] = re.findall(r'<script id="(?:report|replay)" type="application/json">([^<]*)</script>', html)
            self.assertEqual(payload, original, name)
            self.assertEqual(sha256(payload.encode()).hexdigest(), plan[name])
        day, night = [json.loads(data[key])["markets"] for key in ("backtest", "overnight")]
        for route, currency in (("US-S", "USD"), ("HK-S", "HKD")):
            self.assertEqual((day[route]["currency"], night[route]["currency"]), (currency, currency))
            for leg in ("strategy", "hold"):
                self.assertEqual(len(day[route]["scenarios"]["original"][leg]["marks"]), 3)
                scenarios = night[route]["scenarios"]
                for cost in ((0, 1, 2) if COSTS else (None,)):
                    with self.subTest(route=route, book=leg, cost=cost):
                        full, gap = self.books(scenarios, route, leg, cost)
                        self.assertEqual(len(full["points"]), 9)
                        self.assertEqual(len(gap["points"]), 9)
                        self.assertNotEqual(full["points"][4]["equity"], "NA")
                        self.assertEqual(gap["points"][4]["equity"], "NA")
                        self.assertEqual(gap["points"][5:], full["points"][5:])
                        self.assertEqual(gap["net"], full["net"])
        self.assertEqual([(c["contract_id"], len(c["events"]))
                          for c in json.loads(data["option_replay"])["contracts"]],
                         [("US-C", 4), ("US-P", 9), ("HK-C", 4), ("HK-P", 9)])

    def books(self, scenarios, route, leg, cost):
        for mode in ("full", "gap"):
            pair = scenarios[mode]
            if cost is not None:
                self.assertEqual(set(pair), {"0", "1", "2"})
                pair = pair[str(cost)]
                self.assertEqual(set(pair), {"strategy", "hold"})
                row = pair[leg]
                self.assertEqual((row["route"], row["book"], row["scenario"], row["cost"]),
                                 (route, leg, mode, cost))
                self.assertEqual(row["fees"], row["points"][-1]["fees"])
                if cost == 0:
                    self.assertEqual([row[k] for k in ("spread", "slippage", "fees")], ["0.00"] * 3)
            yield pair[leg]

    def test_skip_never_picks_up_existing_results(self):
        page = collect(set(VIEWS))
        self.assertEqual(slots(page), {"plan": json.dumps(dict.fromkeys(VIEWS))})
        with self.assertRaises(KeyError):
            document({})

    def test_changed_view_rejected_before_adaptation(self):
        for name in VIEWS:
            raw = (ROOT / name / "apps/web" / name / "app.jsx").read_bytes()
            with self.assertRaises(ValueError):
                component(name, raw + b" ")
            adapter = (WEB / name / "view.jsx").read_text(encoding="utf-8")
            self.assertEqual(adapter, component(name, raw))
            self.assertNotIn("createRoot(", adapter)
            self.assertNotIn("getElementById(", adapter)
            if name == "overnight":
                with self.assertRaises(ValueError):
                    component(name, raw, costs=not COSTS)
                self.assertNotIn("readReport(", adapter)
                self.assertEqual(adapter.count("canSelectScenario() && select("), 2 if COSTS else 1)
                if COSTS:
                    self.assertEqual((WEB / name / "results.mjs").read_bytes(),
                                     (ROOT / name / "apps/web" / name / "results.mjs").read_bytes())


if __name__ == "__main__":
    # Browser negative control. Exercise the real skip path with no new inputs.
    with (WEB / "dist/skipped.html").open("x", encoding="utf-8") as out:
        out.write(collect(set(VIEWS)))
