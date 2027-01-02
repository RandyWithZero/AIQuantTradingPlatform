"""Check the full build against the three originals, without another replay."""

import json
import re
import subprocess
import unittest
from hashlib import sha256

from .assemble import COSTS, REPORTS, ROOT, VIEWS, WEB, collect, component, document


def slots(page):
    pairs = re.findall(r'<script type="application/json" id="(\w+)">([^<]*)</script>', page)
    if len(pairs) != len(dict(pairs)):
        raise ValueError("duplicate slot")
    return dict(pairs)


def float_signal(raw):
    """Change one token in the actual #46 canonical payload for both consumers."""
    evidence = json.loads(raw)
    point = evidence["groups"]["US-S/full/strategy"]["second"][1]
    if point["event"] != "U2" or type(point["signal"]) is not int or point["signal"] != 10:
        raise ValueError("expected U2 integer signal 10")
    point["signal"] = 10.0
    damaged = json.dumps(evidence, sort_keys=True, separators=(",", ":"), allow_nan=False)
    token = '"signal":10.0,'
    if damaged.count(token) != 1 or damaged.replace(token, '"signal":10,') != raw:
        raise ValueError("expected only one U2 signal type change")
    return damaged


class Navigation(unittest.TestCase):
    def test_cli_signal_type(self):
        original = slots((WEB / "dist/index.html").read_text(encoding="utf-8"))["comparison"]
        for raw, code in ((original, 0), (float_signal(original), 1)):
            with self.subTest(expected_exit=code):
                result = subprocess.run(["node", WEB / "report_hub/compare-cli.mjs"],
                                        input=raw.encode(), stdout=subprocess.PIPE, check=False)
                self.assertEqual(result.returncode, code)
                if code:
                    self.assertIn(b'"signal":10.0,', result.stdout)
                plan, *rows = map(json.loads, result.stdout.splitlines())
                self.assertEqual(plan["plan"], json.loads(original)["plan"])
                self.assertEqual(len(rows), 8)
                self.assertEqual(rows[0]["key"], "US-S/full/strategy")
                self.assertEqual(rows[0]["result"], dict(state="diff", point="U2", path="second", field="signal")
                                 if code else dict(state="match"))
                signal = rows[0]["rows"]["second"][1]["signal"]
                self.assertIs(type(signal), float if code else int)
                self.assertEqual(signal, 10)
                self.assertEqual([row["result"] for row in rows[1:]], [dict(state="match")] * 7)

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
        self.assertEqual(set(plan), set(REPORTS))
        self.assertEqual(set(data), set(REPORTS))
        for name, payload in data.items():
            self.assertEqual(sha256(payload.encode()).hexdigest(), plan[name])
            if name == "comparison":
                self.assertEqual(len(json.loads(payload)["groups"]), 8)
                continue
            if name not in VIEWS:
                self.assertEqual(payload, (ROOT / name / "report.json").read_text(encoding="utf-8"))
                continue
            path = ROOT / name / "apps/web/dist" / name / "index.html"
            html = path.read_text(encoding="utf-8")
            [original] = re.findall(r'<script id="(?:report|replay)" type="application/json">([^<]*)</script>', html)
            self.assertEqual(payload, original, name)
        day, night = [json.loads(data[key])["markets"] for key in ("backtest", "overnight")]
        for route, currency in (("US-S", "USD"), ("HK-S", "HKD")):
            self.assertEqual((day[route]["currency"], night[route]["currency"]), (currency, currency))
            grid = day[route]["scenarios"]
            self.assertEqual(set(grid), {"original", "corrected", "at-cutoff", "late", "settled", "unknown"})
            self.assertEqual(grid["settled"]["comparison"], "0.00")
            self.assertEqual(grid["unknown"]["comparison"], "NA")
            for leg in ("strategy", "hold"):
                self.assertEqual(len(grid["original"][leg]["marks"]), 3)
                settled, pending = grid["settled"][leg], grid["unknown"][leg]
                for case in (settled, pending):
                    self.assertEqual(case["points"][:3], grid["original"]["prefix"][leg])
                self.assertEqual((settled["net"], settled["pending"]),
                                 ("-211.20" if route == "US-S" else "-211.00", 0))
                self.assertEqual(pending["pending"], 10 if route == "US-S" else 100)
                self.assertEqual([pending[k] for k in ("credit", "equity", "net", "drawdown")], ["NA"] * 4)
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
            if cost is not None:
                row = pair[leg]
                self.assertEqual((row["route"], row["book"], row["scenario"], row["cost"]),
                                 (route, leg, mode, cost))
                self.assertEqual(row["fees"], row["points"][-1]["fees"])
                if cost == 0:
                    self.assertEqual([row[k] for k in ("spread", "slippage", "fees")], ["0.00"] * 3)
            yield pair[leg]

    def test_skip_never_picks_up_existing_results(self):
        page = collect(set(REPORTS))
        self.assertEqual(slots(page), {"plan": json.dumps(dict.fromkeys(REPORTS))})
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
            if name == "backtest":
                self.assertNotIn("readReport(", adapter)
                self.assertNotIn("initial.", adapter)
                self.assertNotIn("initial?.", adapter)
                self.assertIn("validSettlement(selected,route,scenario,market?.scenarios?.original)", adapter)
                for arg in ("key", "'settled'", "'unknown'"):
                    self.assertEqual(adapter.count("canSelectScenario() && select(" + arg + ")"), 1)
                self.assertEqual((WEB / name / "delisting.mjs").read_bytes(),
                                 (ROOT / name / "apps/web" / name / "delisting.mjs").read_bytes())
            if name == "overnight":
                self.assertIn("canSelectScenario, comparison})", adapter)
                self.assertEqual(adapter.count("{comparison(scenario," + ("cost" if COSTS else "1") + ")}"), 1)
                with self.assertRaises(ValueError):
                    component(name, raw, costs=not COSTS)
                self.assertNotIn("readReport(", adapter)
                self.assertEqual(adapter.count("canSelectScenario() && select("), 2 if COSTS else 1)
                if COSTS:
                    self.assertEqual((WEB / name / "results.mjs").read_bytes(),
                                     (ROOT / name / "apps/web" / name / "results.mjs").read_bytes())


def invalid_days(raw):
    for market in ("US", "HK"):
        for mode in ("settled", "unknown"):
            for book in ("strategy", "hold"):
                report = json.loads(raw)
                leg = report["markets"][market + "-S"]["scenarios"][mode][book]
                if mode == "settled":
                    leg["net"] = "0.00"
                else:
                    leg["points"][2]["equity"] = "0.00"
                yield f"day-{market}-{mode}-{book}", report


def invalid_grids(raw):
    # Keep the active profile's original books intact. Add only foreign keys
    # to one market and mode at a time, using copies of that grid's own books.
    for market in ("US", "HK"):
        for mode in ("full", "gap"):
            report = json.loads(raw)
            grid = report["markets"][market + "-S"]["scenarios"][mode]
            if COSTS:
                grid.update(grid["1"])
            else:
                books = grid.copy()
                grid.update(dict.fromkeys(("0", "1", "2"), books))
            yield f"mixed-{market}-{mode}", report
    if COSTS:
        for tier in ("0", "1", "2"):
            report = json.loads(raw)
            pair = report["markets"]["US-S"]["scenarios"]["gap"][tier]
            pair["extra"] = pair["hold"]
            yield f"extra-US-{tier}", report


def invalid_closes(raw):
    for market in ("US", "HK"):
        modes = ["at", "after", "new-at", "new-after"]
        if market == "HK":
            modes.append("afternoon")
        for mode in modes:
            for book in ("strategy", "hold", "both"):
                # Also remove both reasons together so column parity alone cannot pass.
                fields = ("reason",) if book == "both" else ("reason", "equity")
                names = ("strategy", "hold") if book == "both" else (book,)
                for field in fields:
                    report = json.loads(raw)
                    pair = report["markets"][market + "-S"]["scenarios"][mode]
                    for name in names:
                        pair[name]["points"][2][field] = None if field == "reason" else "0.00"
                    yield f"close-{market}-{mode}-{book}-{field}", report


def invalid_equities(raw):
    # Change one cell only, including the first recovered mark after a late notice.
    for market in ("US", "HK"):
        for book in ("strategy", "hold"):
            for mode, indices in (("missing", range(4, 8)), ("late", (4, 5))):
                for index in indices:
                    report = json.loads(raw)
                    pair = report["markets"][market + "-S"]["scenarios"][mode]
                    point = pair[book]["points"][index]
                    recovered = mode == "late" and index == 5
                    point["equity"] = "NA" if recovered else "0.00"
                    yield f"equity-{market}-{book}-{mode}-{index}", report


if __name__ == "__main__":
    # Browser negative control. Exercise the real skip path with no new inputs.
    with (WEB / "dist/skipped.html").open("x", encoding="utf-8") as out:
        out.write(collect(set(REPORTS)))
    # Build the matching plan before the first navigation, never mutate a live slot.
    data = slots((WEB / "dist/index.html").read_text(encoding="utf-8"))
    with (WEB / "dist/comparison-float.html").open("x", encoding="utf-8") as out:
        out.write(document({**data, "comparison": float_signal(data["comparison"])}))
    for case in ("drift", "incomplete", "not-run"):
        evidence = json.loads(data["comparison"])
        target = evidence["groups"]["US-S/full/strategy"]
        if case == "drift":
            target["resumed"][4]["cash"] += 1
        if case == "incomplete":
            del target["second"]
        raw = None if case == "not-run" else json.dumps(evidence, allow_nan=False)
        with (WEB / "dist" / f"comparison-{case}.html").open("x", encoding="utf-8") as out:
            out.write(document({**data, "comparison": raw}))
    for kind, fixtures in (("backtest", invalid_days), ("overnight", invalid_grids), ("split", invalid_equities),
                           ("half_day", invalid_closes)):
        for name, report in fixtures(data[kind]):
            payload = json.dumps(report, allow_nan=False).replace("<", "\\u003c")
            with (WEB / "dist" / (name + ".html")).open("x", encoding="utf-8") as out:
                out.write(document({**data, kind: payload}))
