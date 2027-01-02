"""Compare the four personal GETs with the original synthetic buyer trials."""

import json
import sqlite3
from contextlib import closing
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import patch

import pytest

from backend.options.chain import Context
from backend.options.long_only import long_only_trial
from backend.personal import option_trial
from personal_evidence import data_version
from test_demo import desk
from test_http import exchange, service
from test_strategy_replay_http import isolated, originals


ROOT = Path(__file__).resolve().parents[2]
SAMPLES = ROOT / "fixtures/synthetic/options"
ENDPOINT = "/api/option-trial/"
UNAVAILABLE = (503, {"error": "OPTION_TRIAL_UNAVAILABLE"})


def reference(route):
    # Rebuild the approved four ticks independently of the HTTP adapter.
    context = Context(**json.loads((SAMPLES / "market.json").read_bytes())["context"])
    case = json.loads((SAMPLES / "long-only.json").read_bytes())[route]
    snapshot = json.loads((ROOT / "contracts/market-v2/examples.json").read_bytes())[route]
    clock = "13:35" if route.startswith("US") else "05:05"
    ticks = []
    for i, (bid, ask) in enumerate(case["books"]):
        at = f"2026-03-09T{clock}:0{i}.000Z"
        doc = dict(snapshot=dict(snapshot, as_of=at), snapshot_id=f"{route}/{at}",
                   available_at=at, received_at=at, adjustment_version="raw-v1",
                   bid_minor=bid, ask_minor=ask, license="SYNTHETIC_ONLY", delayed=False)
        ticks.append((at, json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()))
    return long_only_trial(route, ticks, context=context)


@pytest.mark.parametrize("route,net", [("US-C", 300), ("US-P", -385), ("HK-C", 200), ("HK-P", -120)])
def test_http_trial(tmp_path, route, net):
    expected = dict(environment="SIMULATOR", account_id="A", live_enabled=False, allow_options=False,
                    initial_cash_minor=1_000_000, **asdict(reference(route)))
    path = tmp_path / "desk.sqlite3"
    with service(path, "new"), closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        before = exchange()
        assert before["status"] == "PAUSED" and not before["orders"] and not before["fills"]
        version, rows = data_version(db), originals(db)
        result = exchange(path=ENDPOINT + route)
        assert json.dumps(result, sort_keys=True) == json.dumps(expected, sort_keys=True)
        assert result["status"] == "OPTIONS_DISABLED" and result["open_contracts"] == 0
        segment, = result["segments"]
        assert segment["outcome"] == "CLOSED" and result["fees_minor"] == 200
        assert result["cash_minor"] == 1_000_000 + net
        gross = (segment["exit_minor"] - segment["entry_minor"]) * result["multiplier"]
        assert result["net_minor"] == gross - 200 == net
        assert exchange() == before and originals(db) == rows and data_version(db) == version
        print("HTTP_TRIAL", json.dumps(result, sort_keys=True))

        # The same selector is still forbidden in the stock configuration.
        base = before["config"]
        command = dict(action="configure", base_config=base, config=dict(base, route=route))
        assert exchange(command, expected=400) == {"error": "CONTROL_DENIED"}
        assert exchange() == before and originals(db) == rows and data_version(db) == version


def test_trial_read_only(tmp_path):
    path = tmp_path / "demo.db"
    url = ENDPOINT + "US-C"
    with desk(tmp_path) as (demo, request), closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        with isolated(demo, db) as sql, patch.object(option_trial, "long_only_trial", wraps=long_only_trial) as run:
            assert request("GET", url, origin="null") == (403, {})
            assert request("GET", url, {"qty": 1}) == (400, {})
            assert request("POST", url, {"action": "start"}) == (404, {})
            for suffix in ("", "US-S", "HK-S", "us-c", "HK-C/", "US-C?qty=2", "US-C/HK-P", "US%2DC"):
                assert request("GET", ENDPOINT + suffix) == (404, {})
            run.assert_not_called()
            assert request("GET", url)[0] == 200
            run.assert_called_once()
            assert sql == []


def test_trial_missing_exit_and_faults(tmp_path, monkeypatch):
    route = "HK-P"
    url = ENDPOINT + route
    case = json.loads((SAMPLES / "long-only.json").read_bytes())[route]
    scope = json.loads((SAMPLES / "market.json").read_bytes())["context"]
    monkeypatch.setattr(option_trial, "SAMPLES", tmp_path)
    market = tmp_path / "market.json"
    quotes = tmp_path / "long-only.json"
    market.write_bytes(json.dumps(dict(context=scope)).encode())
    with desk(tmp_path) as (_, request):
        assert request("GET", url) == UNAVAILABLE
        case["books"][3][0] = None
        quotes.write_bytes(json.dumps({route: case}).encode())
        status, open_trial = request("GET", url)
        assert status == 200 and open_trial["open_contracts"] == 1
        segment, = open_trial["segments"]
        assert segment["outcome"] == "OPEN" and segment["entry_minor"] == 124
        assert open_trial["net_minor"] is segment["net_minor"] is segment["exit_minor"] is None
        assert (open_trial["cash_minor"], open_trial["fees_minor"]) == (994940, 100)
        for flag in ("live_enabled", "allow_options"):
            market.write_bytes(json.dumps(dict(context=dict(scope, **{flag: True}))).encode())
            assert request("GET", url) == UNAVAILABLE
        market.write_bytes(json.dumps(dict(context=scope)).encode())
        case["books"][3][0] = 127  # Off tick, must not fall back to the open result.
        quotes.write_bytes(json.dumps({route: case}).encode())
        assert request("GET", url) == UNAVAILABLE
        good = reference(route)
        for wrong in (replace(good, route="US-P"), replace(good, status="ENABLED")):
            with patch.object(option_trial, "long_only_trial", return_value=wrong):
                assert request("GET", url) == UNAVAILABLE
