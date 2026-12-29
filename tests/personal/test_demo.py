"""Approved, isolated, local-only integration suite. No external services."""
from contextlib import closing, contextmanager
from dataclasses import replace
from functools import partial

import pytest

from backend.backtest import personal as feed
from backend.personal import engine
from backend.personal.engine import DEFAULT, Engine


def start(demo, **changes):
    initial = demo.state()
    assert initial["status"] == "PAUSED"
    assert (initial["environment"], initial["account_id"]) == ("SIMULATOR", "A")
    assert initial["live_enabled"] is initial["allow_options"] is False
    assert initial["allowed_actions"] == ["configure", "start", "stop"]
    demo.control(dict(action="configure", config=dict(DEFAULT, **changes)))
    assert demo.control(dict(action="start"))["allowed_actions"] == ["pause", "stop"]


@pytest.mark.parametrize("route,qty,currency,cash,net,rate,drawdown", [
    ("US-S", 10, "USD", 989900, -600, -6, 7),
    ("HK-S", 200, "HKD", 599900, -20100, -201, 278),
])
def test_open_mark_and_stop(tmp_path, route, qty, currency, cash, net, rate, drawdown):
    with closing(Engine(tmp_path / "demo.db")) as demo:
        start(demo, route=route, qty=qty)
        for _ in range(3):
            demo.tick()
            assert demo.state()["status"] == "RUNNING"
        demo.tick()
        state = demo.state()
        assert state["status"] == "STOPPED" and state["logs"][-1]["code"] == "STOP_LOSS"
        assert state["stop_reason"] == "STOP_LOSS"
        assert len(state["quotes"]) == 4
        row, = demo._load()["orders"]
        assert row["status"] == "FILLED" and row["state"]["reserved"] == 0
        assert [a["stage"] for a in row["audit"]] == ["T1", "T2", "CALL", "H3"]
        assert [row["counts"][k] for k in ("calls", "submissions", "acceptances", "fills")] == [1]*4
        fill, = state["fills"]
        assert fill["order_id"] == row["order_id"] and fill["execution_id"] == row["execution_id"]
        assert dict(currency=currency, cash_minor=cash, shares=qty, reserved_minor=0, reserved_shares=0) in state["accounts"]
        assert state["metrics"] == [dict(strategy="demo", currency=currency, fees_minor=100,
                                         net_minor=net, return_bps=rate, max_drawdown_bps=drawdown,
                                         win_rate_bps=None, realized_minor=0, closed_trades=0)]
        demo.tick()
        assert demo.state() == state


@pytest.mark.parametrize("route,qty,bad_price", [("US-S", 10, None), ("HK-S", 200, 2001)])
def test_bad_quote_after_buy_survives_restart(tmp_path, monkeypatch, route, qty, bad_price):
    path = tmp_path / "demo.db"

    def check_invalid(demo):
        state = demo.state()
        assert state["status"] == "REVIEW" and state["allowed_actions"] == []
        assert demo._load()["valuation_invalid"] is state["valuation_invalid"] is True
        assert state["metrics"] == [dict(before["metrics"][0], net_minor=None, return_bps=None,
                                         max_drawdown_bps=None)]
        for field in ("accounts", "fills", "orders", "quotes"):
            assert state[field] == before[field]
        assert demo.db.execute("SELECT revision,head FROM core_book").fetchone() == journal
        assert demo._load()["orders"] == original

    with closing(Engine(path)) as demo:
        start(demo, route=route, qty=qty)
        demo.tick()
        before = demo.state()
        original = demo._load()["orders"]
        journal = demo.db.execute("SELECT revision,head FROM core_book").fetchone()
        assert len(before["quotes"]) == len(before["fills"]) == 1
        assert not before["valuation_invalid"]
        assert before["metrics"][0]["net_minor"] == -100
        assert before["metrics"][0]["fees_minor"] == 100
        tape = feed._TAPES[route]
        with monkeypatch.context() as patch:
            patch.setitem(feed._TAPES, route, replace(tape, prices=(tape.prices[0], bad_price)))
            with pytest.raises(ValueError, match="^INVALID_QUOTE$"):
                demo.tick()
        assert demo.state()["logs"][-1]["code"] == "INVALID_QUOTE"
        check_invalid(demo)
    # Even with valid prices available again, restart cannot advance or revalue.
    with closing(Engine(path)) as demo:
        demo.tick()
        with pytest.raises(ValueError, match="CONTROL_DENIED"):
            demo.control(dict(action="start"))
        check_invalid(demo)


def test_zero_net_mark_survives_pause_and_restart(tmp_path):
    # Five shares gaining 20 cents each exactly cover the 100-cent demo fee.
    path = tmp_path / "demo.db"
    with closing(Engine(path)) as demo:
        start(demo, qty=5)
        demo.tick()
        demo.tick()
        paused = demo.control({"action": "pause"})
        metric, = paused["metrics"]
        assert metric["fees_minor"] == 100
        assert metric["net_minor"] == metric["return_bps"] == 0
        assert metric["win_rate_bps"] is None
    with closing(Engine(path)) as demo:
        resumed = demo.control({"action": "start"})
        assert resumed["status"] == "RUNNING" and resumed["valuation_invalid"] is False
        assert resumed["metrics"] == paused["metrics"] and resumed["quotes"] == paused["quotes"]


def test_tighter_stop_precedes_eof(tmp_path, monkeypatch):
    path = tmp_path / "demo.db"
    with closing(Engine(path)) as demo:
        start(demo, stop_loss_bps=700)
        for _ in range(5):
            demo.tick()
        before = demo.control({"action": "pause"})
        assert len(before["quotes"]) == 5 and before["quotes"][-1]["price_minor"] == 940
        assert before["fills"][0]["price_minor"] == 1000
        demo.control(dict(action="configure", config=dict(DEFAULT, stop_loss_bps=500)))
        monkeypatch.setattr(engine, "frame", lambda *args: pytest.fail("read past last mark"))
        stopped = demo.control({"action": "start"})
        assert stopped["logs"][-1]["code"] == "STOP_LOSS"
        demo.tick()
        assert demo.state() == stopped
    with closing(Engine(path)) as demo:
        for state in (stopped, demo.state()):
            assert state["status"] == "STOPPED" and state["allowed_actions"] == []
            assert state["stop_reason"] == "STOP_LOSS" and state["valuation_invalid"] is False
            for key in ("orders", "fills", "quotes", "metrics", "accounts"):
                assert state[key] == before[key]


@pytest.mark.parametrize("changes", [dict(max_shares=9), dict(max_order_minor=9999),
                                     dict(qty=1000, max_shares=1000, max_order_minor=1000000)])
def test_risk_rejection_preserves_cash(tmp_path, changes):
    with closing(Engine(tmp_path / "demo.db")) as demo:
        start(demo, **changes)
        initial = demo.state()
        demo.tick()
        state = demo.state()
        order, = state["orders"]
        assert (order["status"], order["reason"]) == ("REJECTED", "LIMIT_EXCEEDED")
        assert "attempt" not in demo._load()["orders"][0]
        assert state["accounts"] == initial["accounts"] and not state["fills"] and not state["metrics"]


def test_pause_and_latched_stop(tmp_path):
    path = tmp_path / "demo.db"
    with closing(Engine(path)) as demo:
        start(demo)
        demo.control({"action": "pause"})
        demo.tick()
        assert not demo.state()["orders"]
        demo.control({"action": "start"})
        demo.control({"action": "stop"})
        demo.tick()
        assert not demo.state()["orders"]
    with closing(Engine(path)) as demo:
        assert demo.state()["allowed_actions"] == []
        assert demo.state()["stop_reason"] == "STOP"
        with pytest.raises(ValueError, match="CONTROL_DENIED"):
            demo.control({"action": "start"})
        demo.tick()
        assert not demo.state()["orders"]


def test_lost_ack_duplicate_and_restart(tmp_path, monkeypatch):
    path = tmp_path / "demo.db"
    monkeypatch.setattr(engine, "Simulator", partial(engine.Simulator, fault="LOSE_ACK"))
    with closing(Engine(path)) as demo:
        start(demo)
        demo.tick()
        row, = demo._load()["orders"]
        assert row["lost_ack"] and row["counts"]["lookups"] == row["counts"]["submissions"] == 1
        assert row["counts"]["barriers"] == 2
        before = demo.state()
        demo.redeliver(row["order_id"], row["callback"].encode())
    with closing(Engine(path)) as demo:
        assert demo.state()["status"] == "PAUSED"
        demo.redeliver(row["order_id"], row["callback"].encode())
        for key in ("fills", "accounts", "orders", "quotes", "metrics"):
            assert demo.state()[key] == before[key]
        demo.control({"action": "start"})
        demo.tick()
        second = demo.state()
        assert second["fills"] == before["fills"] and len(second["quotes"]) == 2
        metric, = second["metrics"]
        assert metric["net_minor"] == 100
        assert metric["return_bps"] == 1
        assert metric["fees_minor"] == 100
        assert metric["max_drawdown_bps"] == 1
        with pytest.raises(ValueError, match="CALLBACK_MISMATCH"):
            demo.redeliver(row["order_id"], b"{}")
        assert demo.state()["status"] == "REVIEW" and demo.state()["fills"] == before["fills"]
        assert demo.state()["valuation_invalid"] is False
        assert demo.state()["metrics"] == second["metrics"]


@pytest.mark.parametrize("cut", ["ready", "attempt", "confirmation"])
def test_restart_never_resends(tmp_path, monkeypatch, cut):
    path = tmp_path / "demo.db"

    def interrupted(*args):
        raise SystemExit

    with closing(Engine(path)) as demo, monkeypatch.context() as patch:
        start(demo)
        if cut == "ready":
            patch.setattr(engine.Simulator, "claim", interrupted)
        elif cut == "attempt":
            patch.setattr(engine.Simulator, "execute", interrupted)
        else:
            patch.setattr(demo, "_book", interrupted)
        with pytest.raises(SystemExit):
            demo.tick()
        assert not demo.state()["fills"]
        assert sum(a["reserved_minor"] for a in demo.state()["accounts"]) == 10000
        original, = demo._load()["orders"]
        if cut == "ready":
            assert "attempt" not in original and "consumption" not in original
    monkeypatch.setattr(engine, "Simulator", interrupted)
    for _ in range(2):
        with closing(Engine(path)) as demo:
            demo.tick()
            state = demo.state()
            if cut in ("ready", "attempt"):
                assert state["status"] == "REVIEW" and not state["fills"]
                assert state["orders"][0]["status"] == ("READY" if cut == "ready" else "ATTEMPTED")
                assert demo._load()["orders"] == [original] and not state["quotes"]
                assert state["allowed_actions"] == [] and state["stop_reason"] is None
                assert state["valuation_invalid"] is False and not state["metrics"]
                assert state["accounts"] == [
                    dict(currency="USD", cash_minor=1000000, shares=0, reserved_minor=10000, reserved_shares=0),
                    dict(currency="HKD", cash_minor=1000000, shares=0, reserved_minor=0, reserved_shares=0),
                ]
            else:
                assert state["status"] == "PAUSED" and len(state["fills"]) == 1
                assert state["orders"][0]["status"] == "FILLED" and len(state["quotes"]) == 1
                assert sum(a["reserved_minor"] for a in state["accounts"]) == 0


def test_no_signal_no_order(tmp_path, monkeypatch):
    with closing(Engine(tmp_path / "demo.db")) as demo:
        start(demo, min_move_bps=102)
        for _ in range(6):
            demo.tick()
        assert demo.state()["status"] == "COMPLETE" and not demo.state()["orders"]
    with closing(Engine(tmp_path / "bad.db")) as demo:
        start(demo)
        monkeypatch.setattr(engine, "frame", lambda *args: dict(
            at="2026-03-09T13:30:00.000Z", price_minor=1000, signal=dict(action="BUY", qty=11)))
        with pytest.raises(ValueError, match="INVALID_SIGNAL"):
            demo.tick()
        assert demo.state()["status"] == "REVIEW" and not demo.state()["orders"]


@pytest.mark.parametrize("change", [dict(route="US-C"), dict(route="HK-P"), dict(model="cloud"),
                                    dict(live_enabled=True), dict(allow_options=True), dict(qty=True)])
def test_fixed_scope(tmp_path, change):
    with closing(Engine(tmp_path / "demo.db")) as demo:
        before = demo.state()
        with pytest.raises(ValueError, match="INVALID_CONFIG"):
            demo.control(dict(action="configure", config=dict(DEFAULT, **change)))
        assert demo.state() == before


def test_existing_database_is_not_reset(tmp_path):
    path = tmp_path / "demo.db"
    with closing(Engine(path)) as demo:
        with pytest.raises(BlockingIOError):
            Engine(path)
        start(demo)
        demo.tick()
        demo.db.execute("DELETE FROM core_journal WHERE kind='BUY'")
    with pytest.raises(ValueError):
        Engine(path)


@contextmanager
def desk(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from http.client import HTTPConnection
    from http.server import HTTPServer
    import json

    from backend.personal.__main__ import AUTHORITY, HOST, ORIGIN, Desk

    with closing(Engine(tmp_path / "demo.db")) as demo, HTTPServer((HOST, 0), Desk) as server:
        server.engine = demo
        server.timeout = 3

        def request(method, path, data, origin):
            headers = {"Host": AUTHORITY, "Origin": origin, "Content-Type": "application/json"}
            with closing(HTTPConnection(*server.server_address, timeout=3)) as conn:
                conn.request(method, path, None if data is None else json.dumps(data), headers)
                response = conn.getresponse()
                return response.status, json.loads(response.read())

        def exchange(method, path, data=None, origin=ORIGIN):
            with ThreadPoolExecutor(max_workers=1) as client:
                result = client.submit(request, method, path, data, origin)
                server.handle_request()
                return result.result()

        yield demo, exchange


def test_bilingual_desk_contract(tmp_path):
    with desk(tmp_path) as (demo, exchange):
        assert exchange("GET", "/api/state") == (200, demo.state())
        assert exchange("POST", "/api/control", dict(action="start"), "null")[0] == 403
        assert demo.state()["status"] == "PAUSED"
        code, state = exchange("POST", "/api/control", dict(action="start"))
        assert code == 200 and state == demo.state() and state["allowed_actions"] == ["pause", "stop"]
        demo.tick()
        code, state = exchange("GET", "/api/state")
        assert code == 200 and state == demo.state() and len(state["fills"]) == 1
        assert "opening_quote" not in state and "issued" not in state["orders"][0]
        assert exchange("POST", "/api/control", dict(action="stop"))[1]["status"] == "STOPPED"
        assert exchange("POST", "/api/control", dict(action="start"))[0] == 400


def test_http_explicit_exit(tmp_path, monkeypatch):
    with desk(tmp_path) as (demo, exchange):
        def control(action, **params):
            return exchange("POST", "/api/control", dict(action=action, **params))

        assert control("start")[0] == 200
        demo.tick()
        code, paused = control("pause")
        assert code == 200 and "exit" in paused["allowed_actions"]
        code, refused = control("exit", exit_id=paused["exit_id"], qty=11)
        assert code == 200 and refused["orders"][-1]["reason"] == "INSUFFICIENT_SHARES"
        assert refused["accounts"] == paused["accounts"]
        code, reduced = control("exit", exit_id=refused["exit_id"], qty=4)
        assert code == 200 and reduced["status"] == "PAUSED"
        assert reduced["orders"][-1]["exit_id"] == refused["exit_id"]
        assert reduced["fills"][-1]["side"] == "SELL" and reduced["accounts"][0]["shares"] == 6
        assert control("exit", exit_id=refused["exit_id"], qty=4)[0] == 400
        assert exchange("GET", "/api/state") == (200, reduced)

        def unavailable(*args):
            raise TimeoutError

        monkeypatch.setattr(engine.exits, "execute", unavailable)
        assert control("exit", exit_id=reduced["exit_id"], qty=6) == (503, {"error": "EXIT_UNCONFIRMED"})
        code, review = exchange("GET", "/api/state")
        assert code == 200 and review["status"] == "REVIEW" and review["allowed_actions"] == []
        assert review["accounts"][0]["reserved_shares"] == 6 and review["fills"] == reduced["fills"]
