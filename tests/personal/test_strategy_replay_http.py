"""Read the saved configuration over loopback without advancing the stock desk."""

import sqlite3
from contextlib import ExitStack, closing, contextmanager
from unittest.mock import patch

import pytest

from backend.backtest import strategy_replay
from backend.personal import broker, engine
from personal_evidence import QUERIES, data_version
from test_demo import OPENING_CASES, desk, start


ENDPOINT = "/api/strategy-replay"
UNAVAILABLE = (503, {"error": "STRATEGY_REPLAY_UNAVAILABLE"})


def originals(db):
    with db:
        db.execute("BEGIN")
        return {name: db.execute(query).fetchall() for name, query in QUERIES.items()}


@contextmanager
def isolated(demo, observer):
    before = demo.state()
    version = data_version(observer)
    rows = originals(observer)
    statements = []
    with ExitStack() as checks:
        demo.db.set_trace_callback(statements.append)
        checks.callback(demo.db.set_trace_callback, None)
        guards = [checks.enter_context(patch.object(obj, method, side_effect=AssertionError(method)))
                  for obj, method in ((engine.Engine, "control"), (engine.Engine, "tick"),
                                      (broker.Simulator, "execute"), (broker.Source, "submit"),
                                      (broker.Source, "match"), (engine.exits, "execute"),
                                      (engine.book, "post"), (engine.book, "mark"))]
        yield statements
        for guard in guards:
            guard.assert_not_called()
    assert not demo.db.in_transaction
    assert originals(observer) == rows
    assert data_version(observer) == version
    assert demo.state() == before


@pytest.mark.parametrize("route,currency,qty,price,at", OPENING_CASES, ids=["US-S", "HK-S"])
def test_saved_strategy_replay(tmp_path, route, currency, qty, price, at):
    path = tmp_path / "demo.db"
    with desk(tmp_path) as (demo, exchange), closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        # The paused desk already has a fill and a different historical threshold.
        start(demo, route=route, qty=qty, min_move_bps=0)
        demo.tick()
        paused = demo.control({"action": "pause"})
        assert len(paused["fills"]) == 1 and paused["first_frame"]["min_move_bps"] == 0
        base = paused["config"]
        for model, threshold, outcome in (("offline", 101, "FILLED"), ("hold_only", 101, "HOLD"),
                                          ("offline", 102, "HOLD"), ("offline", 101, "REJECTED")):
            limit = qty * price - int(outcome == "REJECTED")
            config = dict(base, model=model, min_move_bps=threshold, max_order_minor=limit)
            command = dict(action="configure", base_config=base, config=config)
            code, saved = exchange("POST", "/api/control", command)
            assert code == 200 and saved["config"] == config
            base = saved["config"]
            assert saved["first_frame"] == paused["first_frame"]
            assert exchange("GET", "/api/state") == (200, saved)
            with isolated(demo, db) as statements, patch.object(
                    strategy_replay, "run", wraps=strategy_replay.run) as run:
                status, report = exchange("GET", ENDPOINT)
                run.assert_called_once_with(config)
                assert statements == ["SELECT body,seal FROM demo WHERE id=1"]
            assert status == 200
            filled = outcome == "FILLED"
            assert report == dict(
                mode="STRATEGY_REPLAY", config=config,
                first_frame=dict(route=route, currency=currency, at=at, model=model,
                                 min_move_bps=threshold, action="HOLD" if outcome == "HOLD" else "BUY",
                                 price_minor=price, reference_minor=990 if route == "US-S" else 1980),
                outcome=outcome, reason="LIMIT_EXCEEDED" if outcome == "REJECTED" else None,
                end_reason="STOP_LOSS" if filled else "COMPLETE",
                end_at=at.replace(":00.000Z", ":03.000Z" if filled else ":04.000Z"),
                end_price_minor=price * (95 if filled else 94) // 100,
                shares=qty if filled else 0, fees_minor=100 if filled else 0,
                net_minor=(-600 if route == "US-S" else -20100) if filled else 0)


@pytest.mark.parametrize("missing", ["min_move_bps", "model"])
def test_replay_request_and_failure_isolation(tmp_path, missing):
    path = tmp_path / "demo.db"
    with desk(tmp_path) as (demo, exchange), closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        with demo._write():
            legacy = demo._load()
            del legacy["config"][missing]
            demo._save(legacy)
        code, state = exchange("GET", "/api/state")
        assert code == 200 and state["config"]["model"] == "offline" and state["first_frame"] is None
        for invalid in (None, "", "unknown", ["offline"]):
            command = dict(action="configure", base_config=state["config"], config=dict(engine.DEFAULT, model=invalid))
            assert exchange("POST", "/api/control", command) == (400, {"error": "CONTROL_DENIED"})
        assert exchange("GET", "/api/state") == (200, state)
        with isolated(demo, db) as statements, patch.object(
                strategy_replay, "run", wraps=strategy_replay.run) as run:
            assert exchange("GET", ENDPOINT, origin="null") == (403, {})
            assert exchange("GET", ENDPOINT + "?qty=1") == (404, {})
            assert exchange("GET", ENDPOINT, {"qty": 1}) == (400, {})
            assert exchange("POST", ENDPOINT, {"action": "start"}) == (404, {})
            run.assert_not_called()
            assert statements == []
            status, report = exchange("GET", ENDPOINT)
            assert status == 200 and report["config"] == engine.DEFAULT
            assert report["config"]["model"] == report["first_frame"]["model"] == "offline"
            run.assert_called_once_with(engine.DEFAULT)
            run.side_effect = ValueError("MODEL_ERROR")
            assert exchange("GET", ENDPOINT) == UNAVAILABLE
            run.side_effect = None
            run.return_value = dict(report, config=dict(engine.DEFAULT, qty=1))
            assert exchange("GET", ENDPOINT) == UNAVAILABLE
            with patch.object(demo, "_load", side_effect=ValueError("OMS_HISTORY_CHANGED")):
                assert exchange("GET", ENDPOINT) == UNAVAILABLE
            assert run.call_count == 3
