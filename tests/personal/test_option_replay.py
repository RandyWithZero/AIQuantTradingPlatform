"""Personal GET, with the QA-02 rows and the delivery controls from #38."""

import csv
import json
import sqlite3
from contextlib import closing
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest

from backend.options.lifecycle import stress
from personal_evidence import data_version
from test_demo import desk, start
from test_http import durable, exchange, service
from test_strategy_replay_http import isolated
from tools.option_replay import __main__ as replay


ENDPOINT = "/api/option-replay"
UNAVAILABLE = (503, {"error": "OPTION_REPLAY_UNAVAILABLE"})
QA = Path(__file__).resolve().parents[1] / "acceptance/simulator/markets/vega.tsv"
MARKS = Path(__file__).resolve().parents[2] / "fixtures/synthetic/option-lifecycle/expected.json"
TERMS = {
    # Currency, contracts, premium multiplier, shares per contract.
    "US-C": ("USD", 1, 100, 100),
    "US-P": ("USD", 3, 37, 75),
    "HK-C": ("HKD", 2, 50, 50),
    "HK-P": ("HKD", 3, 40, 60),
}


@pytest.mark.parametrize("market", ["US", "HK"])
def test_market(tmp_path, market):
    path = tmp_path / "desk.sqlite3"
    with service(path, "new"), closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        before = exchange()
        assert before["status"] == "PAUSED"
        version, original = data_version(db), durable(path, before)
        data = exchange(path=ENDPOINT)
        assert exchange(path=ENDPOINT + "?market=" + market, expected=404) == {}
        assert exchange({"action": "start"}, expected=404, path=ENDPOINT) == {}
        assert exchange() == before
        assert durable(path, before) == original
        assert data_version(db) == version

    assert (data["environment"], data["account_id"]) == ("SIMULATOR", "A")
    assert data["live_enabled"] is data["allow_options"] is False
    assert [c["contract_id"] for c in data["contracts"]] == list(TERMS)
    assert [len(c["events"]) for c in data["contracts"]] == [4, 9, 4, 9]
    with QA.open(encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream, delimiter="\t"))
    marks = json.loads(MARKS.read_bytes())["stress"]
    for contract in data["contracts"]:
        route = contract["contract_id"]
        if not route.startswith(market + "-"):
            continue
        terms = contract["terms"]
        assert (contract["market"], contract["status"]) == (market, "OPTIONS_DISABLED")
        assert terms["deliverable"]["unit"] == "SHARE"
        assert (contract["currency"], contract["contracts"], terms["multiplier"],
                terms["deliverable"]["qty"]) == TERMS[route]
        expected = [r for r in rows if r["route"] == route]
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
        currency, count, multiplier, delivery = TERMS[route]
        assert contract["stress"] == dict(
            contract_id=route, currency=currency, contracts=count, multiplier=multiplier,
            shares_per_contract=delivery, net_shares=shares, status="OPTIONS_DISABLED",
            points=[dict(spot_minor=spot, pnl_minor=pnl) for spot, pnl in marks[route]],
        )


@pytest.mark.parametrize("market", ["US", "HK"])
def test_fresh_cursor_no_stale_result(tmp_path, monkeypatch, market):
    original_index = replay.read_index
    create = replay.offline.create
    journals = []

    def track(path, context):
        assert path.parent.parent == Path("/tmp") and path not in journals
        journals.append(path)
        create(path, context)

    def changed(*, route, context):
        source = original_index(route=route, context=context)
        if route != market + "-P":
            return source
        pages = source.pages
        if fault == "duplicate":
            pages = pages[:5] + pages + pages[::-1]
        elif fault == "missing":
            pages = pages[:-1]
        else:
            reverse = json.loads(pages[4])
            reverse["event"]["target"] = route + "/6"
            pages = pages[:4] + (json.dumps(reverse).encode(),) + pages[5:]
        return replace(source, pages=pages)

    monkeypatch.setattr(replay.offline, "create", track)
    path = tmp_path / "demo.db"
    with desk(tmp_path) as (demo, request), closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        start(demo, route=market + "-S", qty=10 if market == "US" else 200)
        demo.tick()
        assert len(demo.control({"action": "pause"})["fills"]) == 1
        with isolated(demo, db) as statements:
            assert request("GET", ENDPOINT, origin="null") == (403, {})
            assert request("GET", ENDPOINT, {"market": market}) == (400, {})
            assert not journals
            status, first = request("GET", ENDPOINT)
            assert status == 200
            monkeypatch.setattr(replay, "read_index", changed)
            fault = "duplicate"
            assert request("GET", ENDPOINT) == (200, first)
            for fault in ("missing", "wrong_target"):
                assert request("GET", ENDPOINT) == UNAVAILABLE
            monkeypatch.setattr(replay, "_PLAN", tmp_path / "absent.json")
            assert request("GET", ENDPOINT) == UNAVAILABLE
            assert statements == []
    assert len(journals) == 4 and all(not path.parent.exists() for path in journals)


@pytest.mark.parametrize("market,other", [("US", "HK"), ("HK", "US")], ids=["US", "HK"])
def test_stress_rejects_whole_batch(tmp_path, market, other):
    original = replay.report()
    assert all("stress" not in c for c in original["contracts"])
    route = market + "-P"
    context = replay.Context(**json.loads(replay._PLAN.read_bytes())["context"])
    terminal = stress.terminal_stress
    valid = terminal(route=route, context=context)
    low, high = valid.points
    path = tmp_path / "demo.db"
    with desk(tmp_path) as (demo, request), closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        start(demo, route=market + "-S", qty=10 if market == "US" else 200)
        demo.tick()
        assert len(demo.control({"action": "pause"})["fills"]) == 1
        raw = deepcopy(original)
        with isolated(demo, db) as statements, patch.object(replay, "report", return_value=raw):
            ok = request("GET", ENDPOINT)
            assert ok[0] == 200 and raw == original
            assert all("stress" in c for c in ok[1]["contracts"])

            def changed(*, route, context):
                return bad if route == valid.contract_id else terminal(route=route, context=context)

            with patch.object(stress, "terminal_stress", changed):
                for bad in (
                    None, terminal(route=other + "-P", context=context),
                    replace(valid, currency=other + "D"), replace(valid, contracts=1),
                    replace(valid, multiplier=valid.shares_per_contract),
                    replace(valid, shares_per_contract=valid.multiplier),
                    replace(valid, net_shares=valid.net_shares + 1),
                    replace(valid, status="ENABLED"), replace(valid, points=(low,)),
                    replace(valid, points=(high, low)),
                    replace(valid, points=(replace(low, spot_minor=low.spot_minor + 1), high)),
                    replace(valid, points=(low, replace(high, pnl_minor=high.pnl_minor - 1))),
                ):
                    assert request("GET", ENDPOINT) == UNAVAILABLE, bad

            put = next(c for c in raw["contracts"] if c["contract_id"] == route)
            for item, key, value in (
                (put["terms"], "strike_minor", put["terms"]["strike_minor"] + 1),
                (put["terms"]["deliverable"], "contract_id", other + "-S"),
                (put["events"][4], "target", route + "/6"),
                (put["events"][3], "cash_delta_minor", put["events"][3]["cash_delta_minor"] - 1),
                (put["events"][-1], "shares", valid.net_shares + 1),
            ):
                with patch.dict(item, {key: value}):
                    assert request("GET", ENDPOINT) == UNAVAILABLE, key
            with patch.dict(raw, contracts=raw["contracts"][:-1]):
                assert request("GET", ENDPOINT) == UNAVAILABLE
            assert request("GET", ENDPOINT) == ok and raw == original
            assert statements == []
