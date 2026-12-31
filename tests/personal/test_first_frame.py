"""One offline observation per stock account, independent of subsequent controls."""
from contextlib import closing
from dataclasses import replace
from unittest.mock import patch

import pytest

from backend.backtest import personal as feed
from backend.personal.engine import DEFAULT, Engine
from test_demo import OPENING_CASES, committed_opening, desk, start


@pytest.mark.parametrize("route,currency,qty,price,at", OPENING_CASES, ids=["US-S", "HK-S"])
@pytest.mark.parametrize("threshold,outcome", [(102, "HOLD"), (101, "REJECTED"), (101, "FILLED")])
def test_first_frame_history(tmp_path, route, currency, qty, price, at, threshold, outcome):
    path = tmp_path / "demo.sqlite3"
    previous = {"US-S": 990, "HK-S": 1980}[route]
    expected = dict(route=route, currency=currency, at=at, price_minor=price,
                    reference_minor=previous, min_move_bps=threshold, model="offline",
                    action="HOLD" if outcome == "HOLD" else "BUY")
    limit = qty * price - 1 if outcome == "REJECTED" else qty * price
    with patch.object(feed, "_offline", wraps=feed._offline) as model:
        with closing(Engine(path, db_mode="new")) as demo:
            start(demo, route=route, qty=qty, min_move_bps=threshold, max_order_minor=limit)
            assert demo.state()["first_frame"] is None
            demo.tick()
            first = demo.state()
            saved, ledger, entries = committed_opening(path)
            assert first["first_frame"] == saved["first_frame"] == expected
            assert first["quotes"] == [dict(route=route, price_minor=price, at=at)]
            if outcome == "HOLD":
                assert first["orders"] == saved["orders"] == []
            else:
                order, = first["orders"]
                assert (order["side"], order["status"], order["at"]) == ("BUY", outcome, at)
                assert order["reason"] == ("LIMIT_EXCEEDED" if outcome == "REJECTED" else None)
            if outcome == "FILLED":
                fill, = ledger["fills"]
                assert fill["order_id"] == first["orders"][0]["order_id"] and fill["fee_minor"] == 100
                assert [p[0] for p in entries] == ["BUY", "MARK"]
            else:
                assert ledger["fills"] == ledger["metrics"] == []
                assert [p[0] for p in entries] == ["MARK"]

            assert demo.control(dict(action="pause"))["first_frame"] == expected
            changed = dict(first["config"], min_move_bps=0 if threshold == 102 else 102)
            reply = demo.control(dict(action="configure", base_config=first["config"], config=changed))
            assert reply["config"] == changed and reply["first_frame"] == expected
            # A response is a projection, not a live reference to the saved record.
            reply["first_frame"]["min_move_bps"] = 9999
            assert demo.state()["first_frame"] == expected

        with closing(Engine(path, db_mode="existing")) as reopened:
            state = reopened.state()
            assert state["status"] == "PAUSED" and state["config"] == changed
            assert state["first_frame"] == expected
            for field in ("orders", "fills", "accounts", "metrics", "quotes"):
                assert state[field] == first[field]
            restored, reread, postings = committed_opening(path)
            assert restored["first_frame"] == expected
            assert restored["orders"] == saved["orders"] and (reread, postings) == (ledger, entries)
            model.assert_called_once_with(route, at, previous, price, threshold)
            reopened.control(dict(action="start", config=changed))
            reopened.tick()
            later = reopened.state()
            assert model.call_count == 2 and len(later["quotes"]) == 2
            assert later["first_frame"] == expected and later["orders"] == first["orders"]


def test_first_frame_uses_returned_action(tmp_path):
    # At this price and zero threshold a recalculation would report BUY.
    at = "2026-03-09T13:30:00.000Z"
    hold = dict(route="US-S", at=at, action="HOLD")
    with closing(Engine(tmp_path / "demo.sqlite3", db_mode="new")) as demo:
        start(demo)
        with patch.object(feed, "predict", return_value=hold) as predict:
            demo.tick()
            predict.assert_called_once_with("US-S", 0, dict(model="offline", min_move_bps=0))
        state = demo.state()
        assert state["first_frame"] == dict(hold, model="offline", min_move_bps=0,
                                             currency="USD", price_minor=1000, reference_minor=990)
        assert state["orders"] == state["fills"] == []


@pytest.mark.parametrize("threshold", [0, 102])
def test_legacy_first_frame_unknown(tmp_path, threshold):
    path = tmp_path / "old.sqlite3"
    with closing(Engine(path, db_mode="new")) as demo:
        start(demo, min_move_bps=threshold)
        demo.tick()
        with demo._write():
            old = demo._load()
            del old["first_frame"]
            demo._save(old)
    with patch.object(feed, "predict", side_effect=AssertionError("replayed model")):
        with closing(Engine(path, db_mode="existing")) as reopened:
            state = reopened.state()
            assert state["quotes"] and bool(state["orders"]) == (threshold == 0)
            assert state["first_frame"] is None
            reply = reopened.control(dict(action="configure", base_config=state["config"],
                                          config=dict(DEFAULT, min_move_bps=101)))
            assert reply["first_frame"] is None
            assert "first_frame" not in committed_opening(path)[0]


def test_first_frame_http(tmp_path, monkeypatch):
    with desk(tmp_path) as (demo, exchange):
        assert exchange("GET", "/api/state")[1]["first_frame"] is None
        # Equality at zero bp is HOLD. The reference must come from this tape.
        tape = feed._TAPES["US-S"]
        with monkeypatch.context() as context:
            context.setitem(feed._TAPES, "US-S", replace(tape, reference=1000))
            start(demo)
            demo.tick()
        expected = dict(route="US-S", currency="USD", at="2026-03-09T13:30:00.000Z",
                        model="offline", action="HOLD", price_minor=1000,
                        reference_minor=1000, min_move_bps=0)
        for method, endpoint, body in [("GET", "/api/state", None),
                                       ("POST", "/api/control", dict(action="pause"))]:
            code, data = exchange(method, endpoint, body)
            assert code == 200 and data["first_frame"] == expected
            assert data["orders"] == data["fills"] == []
        invalid = dict(DEFAULT, first_frame=expected)
        command = dict(action="configure", base_config=data["config"], config=invalid)
        assert exchange("POST", "/api/control", command)[0] == 400
        assert demo.state()["first_frame"] == expected
