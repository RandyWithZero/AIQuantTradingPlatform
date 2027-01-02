"""End-to-end report checks against the separate QA-02 hand calculations."""

import csv
import json
from dataclasses import replace
from pathlib import Path

import pytest

from tools.option_replay import __main__ as cli


ROOT = Path(__file__).resolve().parents[3]
QA = ROOT / "tests/acceptance/simulator/markets/vega.tsv"
TERMS = {
    # market, currency, contracts, premium multiplier, delivery shares per contract
    "US-C": ("US", "USD", 1, 100, 100),
    "US-P": ("US", "USD", 3, 37, 75),
    "HK-C": ("HK", "HKD", 2, 50, 50),
    "HK-P": ("HK", "HKD", 3, 40, 60),
}


def test_all_events_and_units(capsys):
    assert cli.main(["--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert (data["environment"], data["account_id"]) == ("SIMULATOR", "A")
    assert data["live_enabled"] is data["allow_options"] is False
    assert [c["contract_id"] for c in data["contracts"]] == list(TERMS)
    with QA.open(encoding="utf-8") as source:
        references = list(csv.DictReader(source, delimiter="\t"))
    assert len(references) == 26
    for contract in data["contracts"]:
        route = contract["contract_id"]
        terms = contract["terms"]
        assert contract["status"] == "OPTIONS_DISABLED"
        assert (contract["market"], contract["currency"], contract["contracts"],
                terms["multiplier"], terms["deliverable"]["qty"]) == TERMS[route]
        quantities = [3, 1, 1, 2, 2, 1, 0, 0, 2] if route.endswith("-P") else (
            [1, 1, 1, 1] if route == "US-C" else [2, 1, 1, 2])
        assert [e["qty"] for e in contract["events"]] == quantities
        expected = [row for row in references if row["route"] == route]
        cash, shares = 300000, 0
        for event, ref in zip(contract["events"], expected, strict=True):
            assert (event["event_id"], event["kind"], event["target"], event["at"]) == (
                ref["event"], ref["kind"], ref["target"] or None, ref["at"])
            assert (event["cash_before_minor"], event["shares_before"]) == (cash, shares)
            cash, shares = int(ref["trial_cash"]), int(ref["trial_shares"])
            assert (event["cash_minor"], event["shares"]) == (cash, shares)
            assert (event["cash_delta_minor"], event["shares_delta"], event["remaining"]) == (
                int(ref["cash_delta"]), int(ref["shares_delta"]), int(ref["remaining"]))
            reversal = route + "/5" if route.endswith("-P") and ref["event"] == route + "/4" else None
            assert event["reversed_by"] == reversal


def test_display_links_originals_not_replacements(capsys):
    assert cli.main([]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert sum("OPTIONS_DISABLED" in line for line in lines) == 4
    for route, low, restored, qty in (("US-P", 133875, 313875, 150), ("HK-P", 98400, 314400, 120)):
        rows = [line.split() for line in lines if line.startswith(route + "/")]
        assert rows[2][-2:] == ["撤销", route + "/2"]
        assert rows[3][-3:] == ["由", route + "/5", "冲回"]
        assert rows[4][:4] == [route + "/5", "REVERSE", "2", "3"]
        line = " ".join(rows[4])
        assert f"{low} → {restored}" in line and f"{qty} → 0 (-{qty})" in line
        assert line.endswith("冲回 " + route + "/4")
        assert rows[5][:4] == [route + "/6", "ASSIGNMENT", "1", "2"]
        assert "冲回" not in " ".join(rows[5])


def change_delivery(monkeypatch, transform):
    # Change only the delivery stream. OMS and Core still read the pinned originals.
    original = cli.read_index

    def changed(*, route, context):
        source = original(route=route, context=context)
        return replace(source, pages=transform(source.pages)) if route == "HK-P" else source

    monkeypatch.setattr(cli, "read_index", changed)


def test_repeat_prefix_reversal_and_late_copies(monkeypatch):
    once = cli.report()
    change_delivery(monkeypatch, lambda p: p[:5] + p + p[::-1])
    assert cli.report() == once


def wrong_target(pages):
    page = json.loads(pages[4])
    page["event"]["target"] = "HK-P/6"
    return pages[:4] + (json.dumps(page).encode(),) + pages[5:]


@pytest.mark.parametrize("change,reason", [
    (lambda p: p[:-1], "PAGE_MISSING"),
    (lambda p: p[:4] + p[5:], "SEQUENCE_INVALID"),
    (wrong_target, "EVENT_CONFLICT"),
])
def test_last_contract_failure_publishes_nothing(monkeypatch, capsys, change, reason):
    change_delivery(monkeypatch, change)
    assert cli.main(["--json"]) == 1
    captured = capsys.readouterr()
    assert captured.out == "" and reason in captured.err
