"""Approved, isolated, local-only integration suite. No external services."""
import json
import sqlite3
from contextlib import ExitStack, closing, contextmanager
from dataclasses import replace
from datetime import timedelta
from functools import partial
from unittest.mock import Mock, patch

import pytest

from backend.backtest import personal as feed
from backend.personal import broker, engine
from backend.personal.engine import DEFAULT, Engine
from backend.simulator.markets.gateway import Gateway
from personal_evidence import QUERIES, data_version


def start(demo, **changes):
    initial = demo.state()
    assert initial["status"] == "PAUSED"
    assert (initial["environment"], initial["account_id"]) == ("SIMULATOR", "A")
    assert initial["live_enabled"] is initial["allow_options"] is False
    assert initial["allowed_actions"] == ["configure", "start", "stop"]
    saved = demo.control(dict(action="configure", base_config=initial["config"], config=dict(DEFAULT, **changes)))
    assert demo.control(dict(action="start", config=saved["config"]))["allowed_actions"] == ["pause", "stop"]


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
            demo.control(dict(action="start", config=before["config"]))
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
        resumed = demo.control({"action": "start", "config": paused["config"]})
        assert resumed["status"] == "RUNNING" and resumed["valuation_invalid"] is False
        assert resumed["metrics"] == paused["metrics"] and resumed["quotes"] == paused["quotes"]


def test_tighter_stop_precedes_eof(tmp_path, monkeypatch):
    path = tmp_path / "demo.db"
    with desk(tmp_path) as (demo, exchange):
        start(demo, stop_loss_bps=700)
        for _ in range(5):
            demo.tick()
        before = demo.control({"action": "pause"})
        assert len(before["quotes"]) == 5 and before["quotes"][-1]["price_minor"] == 940
        assert before["fills"][0]["price_minor"] == 1000
        assert before["config"]["stop_loss_bps"] == 700
        stale = dict(action="start", config=before["config"])
        tighter = dict(before["config"], stop_loss_bps=500)
        saved = demo.control(dict(action="configure", base_config=before["config"], config=tighter))
        assert saved["status"] == "PAUSED" and saved["config"] == tighter
        assert "start" in saved["allowed_actions"]
        monkeypatch.setattr(engine, "frame", lambda *args: pytest.fail("read past last mark"))

        # The 600 bp loss crosses only the new limit. A stale click must not trigger that stop.
        paused = committed_opening(path)
        with patch.object(demo, "_resume", wraps=demo._resume) as resume:
            assert exchange("POST", "/api/control", stale) == (409, {"error": "CONFIG_CHANGED"})
            resume.assert_not_called()
        assert exchange("GET", "/api/state") == (200, saved)
        assert committed_opening(path) == paused

        code, stopped = exchange("POST", "/api/control", dict(action="start", config=saved["config"]))
        assert code == 200 and stopped["config"] == tighter and stopped["status"] == "STOPPED"
        assert stopped["stop_reason"] == stopped["logs"][-1]["code"] == "STOP_LOSS"
        # The same stale request must now fail authorization before configuration comparison.
        assert exchange("POST", "/api/control", stale) == (400, {"error": "CONTROL_DENIED"})
        assert exchange("GET", "/api/state") == (200, stopped)
        demo.tick()
        assert demo.state() == stopped
    with closing(Engine(path)) as demo:
        for state in (stopped, demo.state()):
            assert state["status"] == "STOPPED" and state["allowed_actions"] == []
            assert state["stop_reason"] == "STOP_LOSS" and state["valuation_invalid"] is False
            for key in ("orders", "fills", "quotes", "metrics", "accounts"):
                assert state[key] == before[key]


def check_risk_rejection(initial, state, row):
    order, = state["orders"]
    assert (order["status"], order["reason"]) == ("REJECTED", "LIMIT_EXCEEDED")
    assert "attempt" not in row
    assert state["accounts"] == initial["accounts"] and not state["fills"] and not state["metrics"]


@pytest.mark.parametrize("changes", [dict(max_shares=9), dict(max_order_minor=9999),
                                     dict(qty=1000, max_shares=1000, max_order_minor=1000000)])
def test_risk_rejection_preserves_cash(tmp_path, changes):
    with closing(Engine(tmp_path / "demo.db")) as demo:
        start(demo, **changes)
        initial = demo.state()
        demo.tick()
        check_risk_rejection(initial, demo.state(), demo._load()["orders"][0])


def committed_opening(path):
    # Pin OMS, the verified ledger projection and raw postings to one read transaction.
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as reader:
        reader.execute("BEGIN")
        body, seal = reader.execute("SELECT body,seal FROM demo WHERE id=1").fetchone()
        oms = json.loads(body)
        assert engine.digest(oms) == seal
        journal = reader.execute("""SELECT kind, original, securities_debit, fee_debit, cash_credit
                                    FROM core_journal ORDER BY seq""")
        postings = [(kind, json.loads(raw), cost, fee, cash) for kind, raw, cost, fee, cash in journal]
        return oms, engine.book.snapshot(reader), postings


@pytest.mark.parametrize("route,currency,qty,price,at,low,exact", [
    ("US-S", "USD", 10, 1000, "2026-03-09T13:30:00.000Z", 9999, 10000),
    ("HK-S", "HKD", 200, 2000, "2026-03-09T05:00:00.000Z", 399999, 400000),
], ids=["US-S", "HK-S"])
def test_opening_order_limit(tmp_path, route, currency, qty, price, at, low, exact):
    assert low + 1 == exact == qty * price
    tick = dict(route=route, at=at, price_minor=price)
    key = engine.digest(["SIMULATOR", "A", "demo", route, at])
    accounts = [dict(currency=c, cash_minor=1_000_000, shares=0) for c in ("USD", "HKD")]
    base = dict(strategy="demo", model="offline", route=route, qty=qty, max_shares=200,
                stop_loss_bps=500, min_move_bps=0)
    requests = []
    for limit in (low, exact):
        path = tmp_path / f"{route}-{limit}.db"
        config = dict(base, max_order_minor=limit)
        with closing(Engine(path, db_mode="new")) as demo:
            start(demo, **config)
            initial = demo.state()
            before, opening, entries = committed_opening(path)
            assert before["orders"] == before["quotes"] == entries == []
            assert opening == dict(accounts=accounts, fills=[], metrics=[])
            demo.tick()
            state = demo.state()
            oms, ledger, postings = committed_opening(path)

        row, = oms["orders"]
        assert before["config"] == oms["config"] == row["config"] == config
        assert oms["quotes"] == [tick] and oms["status"] == "RUNNING"
        assert row["signal"] == dict(action="BUY", qty=qty)
        assert (row["key"], row["order_id"], row["strategy"], row["currency"]) == (key, "I" + key, "demo", currency)
        assert (row["route"], row["at"], row["price_minor"], row["qty"]) == (route, at, price, qty)
        assert row["raw"] == oms["opening_quote"]
        t1 = row["audit"][0]
        assert (t1["stage"], t1["route"], t1["at"]) == ("T1", route, at)
        assert t1["request_hash"] and t1["quote_hash"]
        requests.append((row["raw"], t1["request_hash"], t1["quote_hash"]))
        assert state["accounts"] == [dict(a, reserved_minor=0, reserved_shares=0) for a in ledger["accounts"]]
        assert state["fills"] == ledger["fills"] and state["metrics"] == ledger["metrics"]
        mark = ("MARK", tick, 0, 0, 0)
        if limit == low:
            check_risk_rejection(initial, state, row)
            assert row["status"] == "REJECTED" and row["reason"] == t1["primary"] == "LIMIT_EXCEEDED"
            assert row["audit"] == [t1] and t1["reserved_delta"] == 0
            assert not {"issued", "work", "state", "consumption", "accepted", "callback"} & row.keys()
            assert ledger == opening and postings == [mark]
        else:
            assert (t1["primary"], t1["reserved_delta"]) == ("SIM_ISSUED", exact)
            assert row["issued"]["mandate"]["limits"]["order_cents"] == exact
            assert row["status"] == row["state"]["status"] == "FILLED" and row["state"]["reserved"] == 0
            assert [row["counts"][k] for k in ("calls", "submissions", "acceptances", "fills")] == [1]*4
            fill = dict(tick, strategy="demo", currency=currency, order_id="I" + key,
                        execution_id="X" + key, qty=qty, fee_minor=100)
            assert ledger["fills"] == [broker.verified_fill(row)] == [fill]
            assert postings == [("BUY", fill, exact, 100, exact + 100), mark]
            assert ledger["accounts"] == [
                dict(a, cash_minor=1_000_000 - exact - 100, shares=qty) if a["currency"] == currency else a
                for a in accounts]
            metric, = ledger["metrics"]
            assert (metric["strategy"], metric["currency"], metric["fees_minor"]) == ("demo", currency, 100)
    assert requests[0] == requests[1]


OPENING_CASES = (
    ("US-S", "USD", 10, 1000, "2026-03-09T13:30:00.000Z"),
    ("HK-S", "HKD", 200, 2000, "2026-03-09T05:00:00.000Z"),
)


def tick_opening(demo, route, at, age_ms):
    now = (engine.instant(at) + timedelta(milliseconds=age_ms)).isoformat(
        timespec="milliseconds").replace("+00:00", "Z")
    with patch.object(demo, "_opening_time", return_value=now) as clock:
        demo.tick()
    clock.assert_called_once_with(route, at)
    return now


@pytest.mark.parametrize("route,currency,qty,price,at", OPENING_CASES, ids=["US-S", "HK-S"])
@pytest.mark.parametrize("age_ms", [4999, 5000])
def test_opening_quote_age(tmp_path, route, currency, qty, price, at, age_ms):
    path = tmp_path / f"{route}-{age_ms}.db"
    tick = dict(route=route, at=at, price_minor=price)
    key = engine.digest(["SIMULATOR", "A", "demo", route, at])
    observations = []
    evidence = broker.Simulator._evidence

    def observe(sim, stage, market):
        value = evidence(sim, stage, market)
        observations.append((stage, value.now, value.portfolio.as_of, value.portfolio.cash_cents,
                             value.portfolio.shares))
        return value

    with ExitStack() as stack:
        # Count entry even if the real method fails or its outer transaction rolls back.
        calls = [stack.enter_context(patch.object(cls, method, autospec=True, side_effect=getattr(cls, method)))
                 for cls in (broker.Source, Gateway) for method in ("submit", "match")]
        stack.enter_context(patch.object(broker.Simulator, "_evidence", observe))
        with closing(Engine(path, db_mode="new")) as demo:
            start(demo, route=route, qty=qty)
            initial = demo.state()
            _, before, entries = committed_opening(path)
            assert entries == [] and before["fills"] == before["metrics"] == []
            assert before["accounts"] == [dict(currency=c, cash_minor=1_000_000, shares=0)
                                          for c in ("USD", "HKD")]
            now = tick_opening(demo, route, at, age_ms)
            state = demo.state()
            oms, ledger, postings = committed_opening(path)

        row, = oms["orders"]
        assert row["signal"] == dict(action="BUY", qty=qty)
        assert row["order_id"] == "I" + key and row["key"] == key
        assert row["at"] == at and row["decision_at"] == now
        assert row["raw"] == oms["opening_quote"] == broker.quote_bytes(initial["config"], tick).decode()
        assert state["quotes"] == oms["quotes"] == [tick]
        assert state["first_frame"] == oms["first_frame"] == dict(
            tick, currency=currency, model="offline", action="BUY", min_move_bps=0,
            reference_minor=990 if route == "US-S" else 1980)
        order = dict(tick, order_id="I" + key, strategy="demo", side="BUY", exit_id=None,
                     currency=currency, qty=qty)
        stages = ["T1"] if age_ms == 5000 else ["T1", "T2", "CALL", "H3"]
        assert observations == [(stage, now, now, 1_000_000, 0) for stage in stages]
        assert [(a["stage"], a["at"]) for a in row["audit"]] == [(stage, now) for stage in stages]
        assert state["accounts"] == [dict(a, reserved_minor=0, reserved_shares=0) for a in ledger["accounts"]]
        mark = ("MARK", tick, 0, 0, 0)
        if age_ms == 5000:
            assert state["orders"] == [dict(order, status="REJECTED", reason="QUOTE_STALE")]
            assert state["status"] == "REVIEW" and state["fills"] == []
            with closing(Engine(path, db_mode="existing")) as restarted:
                assert restarted.state() == state
            assert committed_opening(path) == (oms, ledger, postings)
            for call in calls:
                call.assert_not_called()
            t1, = row["audit"]
            assert t1["primary"] == row["reason"] == "QUOTE_STALE" and t1["reserved_delta"] == 0
            assert row["status"] == "REJECTED" and oms["status"] == "REVIEW"
            assert not {"issued", "state", "attempt", "consumption", "accepted", "callback"} & row.keys()
            assert ledger == before and postings == [mark]
            return

        assert state["orders"] == [dict(order, status="FILLED", reason=None, decision_at=now)]
        assert row["status"] == "FILLED" and row["state"]["reserved"] == 0
        assert row["audit"][0]["primary"] == "SIM_ISSUED"
        assert json.loads(row["ack"])["occurred_at"] == json.loads(row["callback"])["occurred_at"] == now
        fill = dict(strategy="demo", route=route, currency=currency, order_id="I" + key,
                    execution_id="X" + key, at=now, qty=qty, price_minor=price, fee_minor=100)
        cost = qty * price
        assert postings == [mark, ("BUY", fill, cost, 100, cost + 100)]
        assert state["fills"] == ledger["fills"] == [fill]
        assert ledger["accounts"] == [
            dict(a, shares=qty, cash_minor=1_000_000 - cost - 100) if a["currency"] == currency else a
            for a in before["accounts"]]
        assert state["metrics"] == ledger["metrics"] == [
            dict(strategy="demo", currency=currency, net_minor=-100, fees_minor=100,
                 return_bps=-1, max_drawdown_bps=1, realized_minor=0, closed_trades=0, win_rate_bps=None)]
        for call in calls:
            call.assert_called_once()
        with closing(Engine(path, db_mode="existing")) as restarted:
            recovered = restarted.state()
            assert recovered["status"] == "PAUSED" and recovered["logs"][-1]["code"] == "RECONCILED"
            assert recovered["orders"] == state["orders"]
            assert recovered["first_frame"] == state["first_frame"]
            assert recovered["fills"] == [fill] and recovered["quotes"] == [tick]
            saved, reread, journal = committed_opening(path)
            assert saved["orders"] == [row] and reread == ledger and journal == postings
            # This one-second tape's next event now predates the fill.
            resumed = restarted.control({"action": "start", "config": recovered["config"]})
            assert resumed["orders"] == state["orders"] and resumed["fills"] == [fill]
            with pytest.raises(ValueError, match="^CLOCK_REGRESSED$"):
                restarted.tick()
            halted, reread, journal = committed_opening(path)
            assert halted["status"] == "REVIEW" and halted["quotes"] == [tick]
            assert halted["orders"] == [row] and reread == ledger and journal == postings
        for call in calls:
            call.assert_called_once()


@pytest.mark.parametrize("change", ["legacy", "missing", "ack", "callback"])
def test_opening_clock_recovery(tmp_path, change):
    path = tmp_path / "clock.db"
    with closing(Engine(path, db_mode="new")) as demo:
        start(demo)
        if change == "legacy":
            demo.tick()
        else:
            with patch.object(demo, "_opening_time", return_value="2026-03-09T13:30:04.999Z"):
                demo.tick()
        # Reseal to exercise the original evidence checks beyond the OMS checksum.
        with demo._write():
            state = demo._load()
            row, = state["orders"]
            assert row["status"] == "FILLED"
            if change in ("legacy", "missing"):
                del row["decision_at"]
            else:
                msg = json.loads(row[change])
                assert msg["occurred_at"] != row["at"]
                row[change] = engine.encode(dict(msg, occurred_at=row["at"])).decode()
            demo._save(state)
    before = committed_opening(path)
    if change == "legacy":
        with closing(Engine(path, db_mode="existing")) as restarted:
            recovered = restarted.state()
            assert recovered["status"] == "PAUSED"
            buy, = recovered["orders"]
            fill, = recovered["fills"]
            assert "decision_at" not in buy and buy["at"] == row["at"] == fill["at"]
        saved, ledger, journal = committed_opening(path)
        assert saved["orders"] == [row] and (ledger, journal) == before[1:]
    else:
        reason = "CLOCK_MISMATCH" if change == "missing" else "CALLBACK_MISMATCH"
        with pytest.raises(ValueError, match=f"^{reason}$"), closing(Engine(path, db_mode="existing")):
            pytest.fail("accepted inconsistent opening time")
        assert committed_opening(path) == before


def test_pause_and_latched_stop(tmp_path):
    path = tmp_path / "demo.db"
    with closing(Engine(path)) as demo:
        start(demo)
        demo.control({"action": "pause"})
        demo.tick()
        assert not demo.state()["orders"]
        demo.control({"action": "start", "config": DEFAULT})
        demo.control({"action": "stop"})
        demo.tick()
        assert not demo.state()["orders"]
    with closing(Engine(path)) as demo:
        assert demo.state()["allowed_actions"] == []
        assert demo.state()["stop_reason"] == "STOP"
        with pytest.raises(ValueError, match="CONTROL_DENIED"):
            demo.control({"action": "start", "config": DEFAULT})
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
        demo.control({"action": "start", "config": before["config"]})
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
        opening = demo.state()["first_frame"]
        assert opening["action"] == "BUY" and opening["at"] == "2026-03-09T13:30:00.000Z"
        assert sum(a["reserved_minor"] for a in demo.state()["accounts"]) == 10000
        original, = demo._load()["orders"]
        if cut == "ready":
            assert "attempt" not in original and "consumption" not in original
    monkeypatch.setattr(engine, "Simulator", interrupted)
    for _ in range(2):
        with closing(Engine(path)) as demo:
            demo.tick()
            state = demo.state()
            assert state["first_frame"] == opening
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


@contextmanager
def expect_model_halt_without_execution(demo, monkeypatch, reason):
    before = demo.state()
    orders = demo._load()["orders"]
    journal = demo.db.execute("SELECT revision,head FROM core_book").fetchone()
    assert journal is not None
    # Guard calls as well as durable state so a rollback cannot hide an attempt.
    with monkeypatch.context() as patch:
        guards = []
        for target, name in ((engine.Simulator, "issue"), (broker.Source, "submit"),
                             (engine.exits, "plan"), (engine.exits, "execute"), (engine.exits, "estimate")):
            guard = Mock(name=name, side_effect=AssertionError(f"unexpected {name}"))
            patch.setattr(target, name, guard)
            guards.append(guard)
        yield
        for guard in guards:
            guard.assert_not_called()
    assert not demo.db.in_transaction
    after = demo.state()
    assert after["status"] == "REVIEW" and after["allowed_actions"] == []
    assert after["logs"][-1]["code"] == reason
    assert demo._load()["orders"] == orders
    assert demo.db.execute("SELECT revision,head FROM core_book").fetchone() == journal
    for field in ("orders", "fills", "accounts", "metrics", "quotes"):
        assert after[field] == before[field]


@pytest.mark.parametrize("route,qty,at,previous,price", [
    ("US-S", 10, "2026-03-09T13:30:00.000Z", 990, 1000),
    ("HK-S", 200, "2026-03-09T05:00:00.000Z", 1980, 2000),
], ids=["US-S", "HK-S"])
def test_open_model_error_before_submit(tmp_path, monkeypatch, route, qty, at, previous, price):
    with closing(Engine(tmp_path / "open.db")) as demo:
        start(demo, route=route, qty=qty, min_move_bps=101)
        initial = demo.state()
        assert initial["orders"] == initial["fills"] == initial["quotes"] == []
        # Keep both frame and predict, including the translation to MODEL_ERROR.
        failed = Mock(side_effect=RuntimeError("offline model unavailable"))
        monkeypatch.setattr(feed, "_offline", failed)
        with expect_model_halt_without_execution(demo, monkeypatch, "MODEL_ERROR"):
            with pytest.raises(ValueError, match="^MODEL_ERROR$"):
                demo.tick()
        failed.assert_called_once_with(route, at, previous, price, 101)
        assert demo.state()["first_frame"] is None


@pytest.mark.parametrize("route,qty,part,currency,cash", [
    ("US-S", 10, 4, "USD", 989900),
    ("HK-S", 200, 100, "HKD", 599900),
], ids=["US-S", "HK-S"])
def test_exit_stale_prediction_before_match(tmp_path, monkeypatch, route, qty, part, currency, cash):
    predict = feed.predict
    calls = []
    opening = None

    def replay(market, index, config):
        nonlocal opening
        calls.append((market, index, config.copy()))
        if len(calls) == 1:
            opening = predict(market, index, config)
        return opening.copy()

    with closing(Engine(tmp_path / "exit.db")) as demo:
        start(demo, route=route, qty=qty, min_move_bps=101)
        monkeypatch.setattr(feed, "predict", replay)
        demo.tick()
        paused = demo.control({"action": "pause"})
        quote, = paused["quotes"]
        order, = paused["orders"]
        fill, = paused["fills"]
        assert opening == dict(route=route, at=quote["at"], action="BUY")
        assert (order["side"], order["status"], order["qty"]) == ("BUY", "FILLED", qty)
        assert fill["order_id"] == order["order_id"] and fill["fee_minor"] == 100
        assert dict(currency=currency, shares=qty, cash_minor=cash,
                    reserved_minor=0, reserved_shares=0) in paused["accounts"]
        assert "exit" in paused["allowed_actions"]
        with expect_model_halt_without_execution(demo, monkeypatch, "INVALID_SIGNAL"):
            with pytest.raises(engine.ExitUnconfirmed, match="^EXIT_UNCONFIRMED$") as error:
                demo.control(dict(action="exit", exit_id=paused["exit_id"], qty=part))
        cause = error.value.__cause__
        assert isinstance(cause, ValueError) and str(cause) == "INVALID_SIGNAL"
        model = dict(model="offline", min_move_bps=101)
        assert calls == [(route, 0, model), (route, 1, model)]


@pytest.mark.parametrize("route,qty,part,currency,cash,minute", [
    ("US-S", 10, 4, "USD", 989900, "2026-03-09T13:30"),
    ("HK-S", 200, 100, "HKD", 599900, "2026-03-09T05:00"),
], ids=["US-S", "HK-S"])
def test_exit_before_delayed_fill_time(tmp_path, monkeypatch, route, qty, part, currency, cash, minute):
    path = tmp_path / f"{route}-delayed-exit.db"
    with closing(Engine(path, db_mode="new")) as demo:
        start(demo, route=route, qty=qty)
        with patch.object(demo, "_opening_time", return_value=minute + ":04.999Z"):
            demo.tick()
        paused = demo.control({"action": "pause"})
        assert paused["status"] == "PAUSED" and "exit" in paused["allowed_actions"]
        assert paused["exit_id"]
        assert dict(currency=currency, shares=qty, cash_minor=cash,
                    reserved_minor=0, reserved_shares=0) in paused["accounts"]
        before, ledger, journal = committed_opening(path)
        assert before["exit_id"] == paused["exit_id"]
        order, = before["orders"]
        fill, = ledger["fills"]
        assert order["status"] == "FILLED" and order["at"] == minute + ":00.000Z"
        assert fill["order_id"] == order["order_id"] and fill["qty"] == qty
        assert fill["at"] == order["decision_at"] == minute + ":04.999Z"
        assert [entry[0] for entry in journal] == ["MARK", "BUY"]
        with expect_model_halt_without_execution(demo, monkeypatch, "CLOCK_REGRESSED"):
            with patch.object(engine, "_replay_tick", wraps=engine._replay_tick) as replay:
                with pytest.raises(engine.ExitUnconfirmed, match="^EXIT_UNCONFIRMED$") as error:
                    demo.control(dict(action="exit", exit_id=paused["exit_id"], qty=part))
            replay.assert_called_once()
            point = replay.call_args.args[1]
            assert point["at"] == minute + ":01.000Z" and point["signal"] == dict(action="HOLD", qty=0)
            cause = error.value.__cause__
            assert isinstance(cause, ValueError) and str(cause) == "CLOCK_REGRESSED"
        after, reread, postings = committed_opening(path)
        assert after["status"] == "REVIEW" and "exit_id" not in after
        assert after["orders"] == [order] and after["quotes"] == before["quotes"]
        assert reread == ledger and postings == journal


@pytest.mark.parametrize("change", [dict(route="US-C"), dict(route="HK-P"), dict(model="cloud"),
                                    dict(live_enabled=True), dict(allow_options=True), dict(qty=True)])
def test_fixed_scope(tmp_path, change):
    with closing(Engine(tmp_path / "demo.db")) as demo:
        before = demo.state()
        with pytest.raises(ValueError, match="INVALID_CONFIG"):
            demo.control(dict(action="configure", base_config=before["config"], config=dict(DEFAULT, **change)))
        assert demo.state() == before


def test_existing_disappears_before_sqlite_open(tmp_path, monkeypatch):
    path = tmp_path / "desk #1.sqlite3"
    moved = tmp_path / "preserved.sqlite3"
    with closing(Engine(path, db_mode="new")) as demo:
        demo.control({"action": "stop"})
    contents = path.read_bytes()
    connect = sqlite3.connect

    def move_before_connect(*args, **kwargs):
        path.rename(moved)
        return connect(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", move_before_connect)
        with pytest.raises(sqlite3.OperationalError) as error:
            Engine(path, db_mode="existing")
    assert error.value.sqlite_errorcode == sqlite3.SQLITE_CANTOPEN
    assert not path.exists() and moved.read_bytes() == contents
    moved.rename(path)
    with closing(Engine(path, db_mode="existing")) as reopened:
        assert reopened.state()["stop_reason"] == "STOP"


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
    from http.client import HTTPConnection
    from http.server import HTTPServer

    from backend.personal.__main__ import AUTHORITY, HOST, ORIGIN, Desk

    with closing(Engine(tmp_path / "demo.db")) as demo, HTTPServer((HOST, 0), Desk) as server:
        server.engine = demo
        server.timeout = 3

        def exchange(method, path, data=None, origin=ORIGIN, *, following=None):
            headers = {"Host": AUTHORITY, "Origin": origin, "Content-Type": "application/json"}
            with ExitStack() as stack:
                # Queue both requests on separate connections before the serial
                # desk handles either. The second client never sees the first reply.
                clients = []
                for body in ([data] if following is None else [data, following]):
                    conn = stack.enter_context(closing(HTTPConnection(*server.server_address, timeout=3)))
                    conn.request(method, path, None if body is None else json.dumps(body), headers)
                    clients.append(conn)
                replies = []
                for conn in clients:
                    server.handle_request()
                    response = conn.getresponse()
                    replies.append((response.status, json.loads(response.read())))
                return replies[0] if following is None else replies

        yield demo, exchange


def test_bilingual_desk_contract(tmp_path):
    with desk(tmp_path) as (demo, exchange):
        assert exchange("GET", "/api/state") == (200, demo.state())
        command = dict(action="start", config=DEFAULT)
        assert exchange("POST", "/api/control", command, "null")[0] == 403
        assert demo.state()["status"] == "PAUSED"
        code, state = exchange("POST", "/api/control", command)
        assert code == 200 and state == demo.state() and state["allowed_actions"] == ["pause", "stop"]
        demo.tick()
        code, state = exchange("GET", "/api/state")
        assert code == 200 and state == demo.state() and len(state["fills"]) == 1
        assert "opening_quote" not in state and "issued" not in state["orders"][0]
        assert exchange("POST", "/api/control", dict(action="stop"))[1]["status"] == "STOPPED"
        assert exchange("POST", "/api/control", command)[0] == 400


def check_config_conflict(demo, exchange, path, request, saved):
    # Use the other editor's committed save as the baseline, including the exit ID.
    before = committed_opening(path)
    assert before[0]["config"] == saved["config"] and saved["status"] == "PAUSED"
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as reader:
        version = data_version(reader)
        rows = [reader.execute(sql).fetchall() for sql in QUERIES.values()]
        statements = []
        with ExitStack() as checks:
            demo.db.set_trace_callback(statements.append)
            checks.callback(demo.db.set_trace_callback, None)
            resume = checks.enter_context(patch.object(demo, "_resume", wraps=demo._resume))
            save = checks.enter_context(patch.object(demo, "_save", wraps=demo._save))
            assert exchange("POST", "/api/control", request) == (409, {"error": "CONFIG_CHANGED"})
            resume.assert_not_called()
            save.assert_not_called()
        assert statements[0] == "BEGIN IMMEDIATE" and statements[-1] == "ROLLBACK"
        assert any("FROM demo" in sql for sql in statements[1:-1])
        assert all(sql.startswith("SELECT ") for sql in statements[1:-1])
        demo.tick()
        assert exchange("GET", "/api/state") == (200, saved)
        assert [reader.execute(sql).fetchall() for sql in QUERIES.values()] == rows
        assert data_version(reader) == version
    assert committed_opening(path) == before


@pytest.mark.parametrize("holding", [False, True], ids=["fresh", "after-fill"])
def test_http_configure_edit_base(tmp_path, holding):
    path = tmp_path / "demo.db"
    with desk(tmp_path) as (demo, exchange):
        if holding:
            start(demo)
            demo.tick()
            demo.control({"action": "pause"})
        code, page_a = exchange("GET", "/api/state")
        base = page_a["config"]
        assert code == 200 and base == DEFAULT and (base["qty"], base["max_shares"]) == (10, 200)
        assert len(page_a["quotes"]) == len(page_a["orders"]) == len(page_a["fills"]) == int(holding)
        stale = dict(action="configure", base_config=base, config=dict(base, qty=11))

        # B tightens the cap while A edits only quantity. A must not restore 200.
        tight = dict(base, max_shares=10)
        command = dict(action="configure", base_config=base, config=tight)
        code, saved = exchange("POST", "/api/control", command)
        assert code == 200 and saved["config"] == tight
        check_config_conflict(demo, exchange, path, stale, saved)

        code, fresh = exchange("GET", "/api/state")
        assert code == 200 and fresh == saved
        revised = dict(fresh["config"], qty=9)
        command = dict(action="configure", base_config=fresh["config"], config=revised)
        code, edited = exchange("POST", "/api/control", command)
        assert code == 200 and edited["status"] == "PAUSED" and edited["config"] == dict(tight, qty=9)
        assert committed_opening(path)[0]["config"] == revised
        if holding:
            # A matching baseline cannot override the market or loosen a filled position's stop.
            for change, error in ((dict(route="HK-S", qty=100), "ROUTE_LOCKED"),
                                  (dict(stop_loss_bps=501), "STOP_LOCKED")):
                with pytest.raises(ValueError, match=f"^{error}$"):
                    demo.control(dict(action="configure", base_config=revised, config=dict(revised, **change)))
            assert demo.state() == edited

        code, stopped = exchange("POST", "/api/control", {"action": "stop"})
        assert code == 200 and stopped["stop_reason"] == "STOP"
        with patch.object(engine, "_check_config", wraps=engine._check_config) as compare:
            assert exchange("POST", "/api/control", stale) == (400, {"error": "CONTROL_DENIED"})
            compare.assert_not_called()
        assert exchange("GET", "/api/state") == (200, stopped)


def test_http_configure_requires_exact_base(tmp_path):
    with desk(tmp_path) as (demo, exchange):
        initial = demo.state()
        old_client = dict(action="configure", config=dict(DEFAULT, qty=11))
        denied = (400, {"error": "CONTROL_DENIED"})
        assert exchange("POST", "/api/control", old_client) == denied
        with pytest.raises(ValueError, match="^INVALID_CONTROL$"):
            demo.control(old_client)
        for invalid in (None, {}, dict(DEFAULT, min_move_bps=False), dict(DEFAULT, min_move_bps=0.0),
                        dict(DEFAULT, extra=True)):
            assert exchange("POST", "/api/control", dict(old_client, base_config=invalid)) == denied
        legacy = {k: v for k, v in DEFAULT.items() if k != "min_move_bps"}
        conflict = (409, {"error": "CONFIG_CHANGED"})
        assert exchange("POST", "/api/control", dict(old_client, base_config=legacy)) == conflict
        assert demo.state() == initial

        with demo._write():
            old = demo._load()
            del old["config"]["min_move_bps"], old["config"]["model"]
            demo._save(old)
        code, displayed = exchange("GET", "/api/state")
        assert code == 200 and displayed["config"] == legacy
        assert exchange("POST", "/api/control", dict(old_client, base_config=DEFAULT)) == conflict
        command = dict(action="configure", base_config=displayed["config"], config=dict(legacy, qty=11))
        code, saved = exchange("POST", "/api/control", command)
        assert code == 200 and saved["config"] == dict(DEFAULT, qty=11)


@pytest.mark.parametrize("holding", [False, True], ids=["fresh", "after-fill"])
@pytest.mark.parametrize("changed", [True, False], ids=["model-changed", "same-config"])
def test_http_start_displayed_config(tmp_path, holding, changed):
    path = tmp_path / "demo.db"
    with desk(tmp_path) as (demo, exchange):
        if holding:
            start(demo)
            demo.tick()
            demo.control({"action": "pause"})
        shown = dict(DEFAULT, model="hold_only")
        setup = dict(action="configure", base_config=DEFAULT, config=shown)
        assert exchange("POST", "/api/control", setup)[0] == 200
        code, page_a = exchange("GET", "/api/state")
        assert code == 200 and page_a["config"] == shown and page_a["status"] == "PAUSED"
        request = dict(action="start", config=page_a["config"])

        # Another client saves before A's next poll. A still submits its displayed values.
        current = dict(shown, model="offline") if changed else shown.copy()
        command = dict(action="configure", base_config=page_a["config"], config=current)
        code, page_b = exchange("POST", "/api/control", command)
        assert code == 200 and page_b["config"] == current and page_b["status"] == "PAUSED"
        history, ledger, postings = committed_opening(path)
        assert history["config"] == current and history["quotes"] == page_b["quotes"]
        assert len(history["quotes"]) == len(history["orders"]) == len(ledger["fills"]) == int(holding)
        assert [p[0] for p in postings] == (["BUY", "MARK"] if holding else [])
        if changed:
            check_config_conflict(demo, exchange, path, request, page_b)
        else:
            code, running = exchange("POST", "/api/control", request)
            assert code == 200 and running["status"] == "RUNNING" and running["config"] == shown
            assert running["quotes"] == page_b["quotes"]
            demo.tick()
            after, book, journal = committed_opening(path)
            assert after["config"] == shown and after["orders"] == history["orders"]
            assert len(after["quotes"]) == int(holding) + 1
            assert book["fills"] == ledger["fills"] and book["accounts"] == ledger["accounts"]
            assert journal == postings + [("MARK", after["quotes"][-1], 0, 0, 0)]


def test_http_start_requires_exact_config(tmp_path):
    with desk(tmp_path) as (demo, exchange):
        initial = demo.state()
        # False and 0.0 compare equal to the default integer threshold in Python.
        for command in (dict(action="start"), dict(action="start", config=None),
                        dict(action="start", config=DEFAULT, extra=True),
                        dict(action="start", config=dict(DEFAULT, min_move_bps=False)),
                        dict(action="start", config=dict(DEFAULT, min_move_bps=0.0))):
            assert exchange("POST", "/api/control", command) == (400, {"error": "CONTROL_DENIED"})
        legacy = {k: v for k, v in DEFAULT.items() if k != "min_move_bps"}
        for config in (legacy, dict(DEFAULT, qty=11), dict(DEFAULT, stop_loss_bps=501)):
            assert exchange("POST", "/api/control", dict(action="start", config=config)) == (
                409, {"error": "CONFIG_CHANGED"})
        assert demo.state() == initial
        with demo._write():
            old = demo._load()
            old["config"] = legacy
            demo._save(old)
        code, displayed = exchange("GET", "/api/state")
        assert code == 200 and displayed["config"] == legacy
        code, running = exchange("POST", "/api/control", dict(action="start", config=displayed["config"]))
        assert code == 200 and running["config"] == legacy and running["status"] == "RUNNING"


def test_broker_reports_plan_before_packets(monkeypatch):
    from backend.personal import broker_view

    expected = [(s, r) for s in ("IBKR", "TIGER") for r in ("US-S", "HK-S")]
    build_plan = broker_view._stock_plan
    sample = broker_view.example
    receive = broker_view.StockReports.receive
    originals = {}
    accepted = []

    def plan():
        assert not originals
        originals.update(build_plan())
        assert set(originals) == set(expected)
        return originals.copy()

    def changed_sample(route):
        assert set(originals) == set(expected)
        row = sample(route)
        if route in ("US-S", "HK-S"):
            row["price_minor"] -= row["binding"]["tick_minor"]
        return row

    def observe(reports, source, raw, *, original):
        route = json.loads(raw)["contract_id"]
        assert original is originals[source, route]
        result = receive(reports, source, raw, original=original)
        assert result is not None
        accepted.append((reports, source, route))
        return result

    monkeypatch.setattr(broker_view, "_stock_plan", plan)
    monkeypatch.setattr(broker_view, "example", changed_sample)
    monkeypatch.setattr(broker_view.StockReports, "receive", observe)
    groups = broker_view.broker_reports()["sources"]
    assert [(s, r) for _, s, r in accepted] == expected
    assert all(receiver is accepted[0][0] for receiver, _, _ in accepted)
    assert [group["source"] for group in groups] == ["IBKR", "TIGER"]
    for group in groups:
        assert [(row["contract_id"], row["match_status"], row["limit_minor"], row["fill_price_minor"])
                for row in group["stocks"]] == [
                    ("US-S", "MATCHED", 1001, 999), ("HK-S", "MATCHED", 2005, 1995)]


def test_broker_reports_fail_closed(tmp_path, monkeypatch):
    from backend.personal import broker_view

    endpoint = "/api/broker-reports"
    unavailable = (503, {"error": "BROKER_REPORTS_UNAVAILABLE"})
    convert = broker_view.convert_option
    stock_packet = broker_view._stock_packet
    load = broker_view.broker_reports
    failures = []
    seen = []

    def observe_read():
        try:
            return load()
        except ValueError as exc:
            failures.append(str(exc.__cause__))
            raise

    def wrong_order(source, route, position, fee):
        raw = stock_packet(source, route, position, fee)
        if (source, route) != ("IBKR", "US-S"):
            return raw
        packet = json.loads(raw)
        # Internally consistent. Only the independent original can reject this ID.
        packet["orderId"] = packet["execution"]["orderId"] = "OTHER"
        return engine.encode(packet)

    def over_limit(source, route, position, fee):
        raw = stock_packet(source, route, position, fee)
        if (source, route) != ("TIGER", "HK-S"):
            return raw
        packet = json.loads(raw)
        packet["trade"]["price_minor"] = 2010  # Valid tick, one above the original limit.
        return engine.encode(packet)

    def wrong_currency(source, raw, *, route, context):
        seen.append((source, route))
        if (source, route) == ("TIGER", "HK-P"):
            packet = json.loads(raw)
            packet["instrument"]["currency"] = "USD"
            raw = engine.encode(packet)
        return convert(source, raw, route=route, context=context)

    with desk(tmp_path) as (demo, exchange):
        start(demo)
        demo.tick()
        before = demo.control({"action": "pause"})
        assert len(before["fills"]) == 1
        statements = []
        with ExitStack() as stack:
            demo.db.set_trace_callback(statements.append)
            stack.callback(demo.db.set_trace_callback, None)
            calls = [stack.enter_context(patch.object(obj, name, autospec=True, side_effect=getattr(obj, name)))
                     for obj, name in ((broker.Source, "submit"), (broker.Source, "match"),
                                       (engine.exits, "execute"), (engine.book, "post"))]
            read = stack.enter_context(patch.object(broker_view, "broker_reports", wraps=observe_read))
            assert exchange("GET", endpoint, origin="null") == (403, {})
            assert exchange("GET", endpoint, {"source": "IBKR"}) == (400, {})
            read.assert_not_called()
            status, reports = exchange("GET", endpoint)
            assert status == 200 and [s["source"] for s in reports["sources"]] == ["IBKR", "TIGER"]
            read.assert_called_once_with()
            for fault in (wrong_order, over_limit):
                with monkeypatch.context() as broken:
                    broken.setattr(broker_view, "_stock_packet", fault)
                    assert exchange("GET", endpoint) == unavailable
                assert exchange("GET", endpoint) == (200, reports)
            assert failures == ["ORIGINAL_MISMATCH", "LIMIT_VIOLATION"]
            with monkeypatch.context() as broken:
                broken.setattr(broker_view, "convert_option", wrong_currency)
                assert exchange("GET", endpoint) == unavailable
                assert seen == [(s, r) for s in ("IBKR", "TIGER") for r in ("US-C", "US-P", "HK-C", "HK-P")]
            with monkeypatch.context() as missing:
                missing.setattr(broker_view, "_OPTION_PLAN", tmp_path / "absent.json")
                assert exchange("GET", endpoint) == unavailable
            assert read.call_count == 7
            for call in calls:
                call.assert_not_called()
        assert statements == []
        assert demo.state() == before


def test_http_explicit_exit(tmp_path, monkeypatch):
    with desk(tmp_path) as (demo, exchange):
        def control(action, **params):
            return exchange("POST", "/api/control", dict(action=action, **params))

        assert control("start", config=DEFAULT)[0] == 200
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
        buy, rejected, sale = reduced["orders"]
        assert buy["decision_at"] == buy["at"] == reduced["fills"][0]["at"]
        assert "decision_at" not in rejected and "decision_at" not in sale
        assert sale["at"] == reduced["fills"][-1]["at"]
        assert control("exit", exit_id=refused["exit_id"], qty=4)[0] == 400
        assert exchange("GET", "/api/state") == (200, reduced)

        def unavailable(*args):
            raise TimeoutError

        monkeypatch.setattr(engine.exits, "execute", unavailable)
        assert control("exit", exit_id=reduced["exit_id"], qty=6) == (503, {"error": "EXIT_UNCONFIRMED"})
        code, review = exchange("GET", "/api/state")
        assert code == 200 and review["status"] == "REVIEW" and review["allowed_actions"] == []
        assert review["accounts"][0]["reserved_shares"] == 6 and review["fills"] == reduced["fills"]


def paused_exit(demo, exchange):
    assert exchange("POST", "/api/control", {"action": "start", "config": DEFAULT})[0] == 200
    demo.tick()
    code, s = exchange("POST", "/api/control", {"action": "pause"})
    assert code == 200 and s["status"] == "PAUSED" and "exit" in s["allowed_actions"]
    assert s["accounts"][0] == dict(currency="USD", shares=10, reserved_shares=0,
                                    cash_minor=989900, reserved_minor=0)
    assert s["metrics"][0]["fees_minor"] == 100
    return {"action": "exit", "exit_id": s["exit_id"], "qty": 4}


@pytest.fixture
def exit_matches(monkeypatch):
    matches = []
    execute = engine.exits.execute

    def count_match(row, cash):
        matches.append(row["exit_id"])
        return execute(row, cash)

    monkeypatch.setattr(engine.exits, "execute", count_match)
    return matches


def check_sale(s, exit_id):
    buy, sale = s["orders"]
    assert buy["status"] == sale["status"] == "FILLED"
    assert (sale["side"], sale["exit_id"], sale["qty"]) == ("SELL", exit_id, 4)
    opening, fill = s["fills"]
    assert (opening["order_id"], opening["qty"], opening["fee_minor"]) == (buy["order_id"], 10, 100)
    assert (fill["side"], fill["order_id"], fill["currency"]) == ("SELL", sale["order_id"], "USD")
    assert (fill["qty"], fill["price_minor"], fill["fee_minor"]) == (4, 1018, 100)
    proceeds = fill["qty"] * fill["price_minor"] - fill["fee_minor"]
    assert s["accounts"][0]["cash_minor"] == 989900 + proceeds == 993872
    assert s["accounts"][0] == dict(currency="USD", shares=6, reserved_shares=0,
                                    cash_minor=993872, reserved_minor=0)
    metric, = s["metrics"]
    assert (metric["strategy"], metric["currency"]) == ("demo", "USD")
    assert metric["fees_minor"] == opening["fee_minor"] + fill["fee_minor"] == 200
    return fill


def committed_sale(path, exit_id):
    # A new reader must see the SELL before the HTTP reply can be lost.
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as reader:
        reader.execute("BEGIN")
        body, seal = reader.execute("SELECT body,seal FROM demo WHERE id=1").fetchone()
        oms = json.loads(body)
        assert engine.digest(oms) == seal
        opening, sale = oms["orders"]
        assert opening["qty"] == 10 and opening["status"] == "FILLED"
        assert (sale["exit_id"], sale["side"], sale["status"]) == (exit_id, "SELL", "FILLED")
        assert sale["qty"] == 4 and sale["reserved_shares"] == 0
        ledger = engine.book.snapshot(reader)
        assert ledger["accounts"][0] == dict(currency="USD", cash_minor=993872, shares=6)
        assert ledger["metrics"][0]["fees_minor"] == 200
        (raw,), = reader.execute("SELECT original FROM core_journal WHERE kind='SELL'")
        fill = json.loads(raw)
        assert fill == ledger["fills"][1] == engine.exits.verified_fill(sale)
        assert len(ledger["fills"]) == 2
        head = reader.execute("SELECT revision,head FROM core_book").fetchone()
        return sale, fill, head


def test_http_exit_committed_read_failure(tmp_path, monkeypatch, exit_matches):
    path = tmp_path / "demo.db"
    first = ValueError("READBACK_LOST")
    errors, reads = [], []
    with desk(tmp_path) as (demo, exchange):
        command = paused_exit(demo, exchange)
        token = command["exit_id"]
        snapshot, control = engine.book.snapshot, demo.control

        def lose_first_read(db):
            if db is demo.db and not db.in_transaction:
                reads.append((committed_sale(path, token), db.total_changes))
                if len(reads) == 1:
                    raise first
            return snapshot(db)

        def observed_control(request):
            try:
                return control(request)
            except engine.ExitUnconfirmed as exc:
                errors.append(exc.__cause__)
                raise

        with monkeypatch.context() as patch:
            patch.setattr(engine.book, "snapshot", lose_first_read)
            patch.setattr(demo, "control", observed_control)
            assert exchange("POST", "/api/control", command) == (503, {"error": "EXIT_UNCONFIRMED"})
        assert len(errors) == 1 and errors[0] is first
        (evidence, changes), = reads
        assert exit_matches == [token]
        # Resolve the original ID via GET only. No second control, write or match.
        assert demo.db.total_changes == changes
        code, recovered = exchange("GET", "/api/state")
        assert code == 200 and recovered["status"] == "PAUSED"
        assert check_sale(recovered, token) == evidence[1]
        assert demo.db.total_changes == changes
        assert committed_sale(path, token) == evidence

    with desk(tmp_path) as (reopened, exchange):
        changes = reopened.db.total_changes
        code, state = exchange("GET", "/api/state")
        assert code == 200 and state["logs"][-1]["code"] == "RECONCILED"
        assert check_sale(state, token) == evidence[1]
        assert reopened.db.total_changes == changes
        assert committed_sale(path, token) == evidence
        assert exit_matches == [token]


@pytest.mark.parametrize("first", ["stop", "exit"])
def test_http_stop_exit_order(tmp_path, first, exit_matches):
    with desk(tmp_path) as (demo, exchange):
        command = paused_exit(demo, exchange)
        stop = {"action": "stop"}
        queued = (stop, command) if first == "stop" else (command, stop)
        a, b = exchange("POST", "/api/control", queued[0], following=queued[1])
        stopped, result = (a, b) if first == "stop" else (b, a)
        code, state = stopped
        assert code == 200 and (state["status"], state["stop_reason"]) == ("STOPPED", "STOP")
        assert state["allowed_actions"] == []
        if first == "stop":
            assert result == (400, {"error": "CONTROL_DENIED"})
            assert len(state["orders"]) == len(state["fills"]) == 1
            assert state["accounts"][0] == dict(currency="USD", shares=10, reserved_shares=0,
                                                 cash_minor=989900, reserved_minor=0)
            assert state["metrics"][0]["fees_minor"] == 100
        else:
            assert result[0] == 200 and result[1]["status"] == "PAUSED"
            token = command["exit_id"]
            assert check_sale(result[1], token) == check_sale(state, token)
            assert committed_sale(tmp_path / "demo.db", token)[1] == state["fills"][1]
        demo.tick()
        assert exchange("GET", "/api/state") == stopped
        assert exit_matches == ([] if first == "stop" else [command["exit_id"]])
