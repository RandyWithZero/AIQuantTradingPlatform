"""Synthetic explicit reductions only. One original account per scenario."""

from contextlib import ExitStack, closing
from os.path import samestat
from unittest.mock import patch

import pytest

from backend.personal import broker, exits
from backend.personal.engine import DEFAULT, Engine, ExitUnconfirmed
from backend.simulator.markets.gateway import Gateway


def pause(demo, *, frames=1, **settings):
    saved = demo.control(dict(action="configure", base_config=DEFAULT, config=dict(DEFAULT, **settings)))
    demo.control(dict(action="start", config=saved["config"]))
    for _ in range(frames):
        demo.tick()
    result = demo.control(dict(action="pause"))
    assert "exit" in result["allowed_actions"]
    return result


def request(snapshot, qty):
    return dict(action="exit", exit_id=snapshot["exit_id"], qty=qty)


def account(snapshot, currency="USD"):
    row, = [a for a in snapshot["accounts"] if a["currency"] == currency]
    return row


def economics(snapshot):
    return {key: snapshot[key] for key in ("accounts", "fills", "metrics", "quotes")}


def journal(demo):
    return demo.db.execute("SELECT revision,head FROM core_book").fetchone()


@pytest.mark.parametrize("route,qty,part,ccy,first_price,last_price,cash", [
    ("US-S", 10, 4, "USD", 1018, 988, 993872),
    ("HK-S", 200, 100, "HKD", 2030, 1970, 802800),
])
def test_split_exit(tmp_path, route, qty, part, ccy, first_price, last_price, cash):
    path = tmp_path / "split.db"
    with closing(Engine(path)) as demo:
        opened = pause(demo, route=route, qty=qty)
        original = request(opened, part)
        reduced = demo.control(original)
        order = reduced["orders"][-1]
        assert (order["exit_id"], order["side"], order["status"]) == (original["exit_id"], "SELL", "FILLED")
        assert account(reduced, ccy) == dict(currency=ccy, shares=qty-part, cash_minor=cash,
                                              reserved_minor=0, reserved_shares=0)
        assert reduced["fills"][-1]["price_minor"] == first_price
        metric, = reduced["metrics"]
        assert metric["closed_trades"] == 0 and metric["win_rate_bps"] is None
        assert metric["fees_minor"] == 200
        assert metric["realized_minor"] == (-68 if route == "US-S" else 2850)
        before = journal(demo)
        for replay in (original, dict(original, qty=qty-part)):
            with pytest.raises(ValueError, match="CONTROL_DENIED"):
                demo.control(replay)
        assert demo.state() == reduced and journal(demo) == before

    with closing(Engine(path)) as demo:
        assert economics(demo.state()) == economics(reduced)
        with pytest.raises(ValueError, match="CONTROL_DENIED"):
            demo.control(original)
        refused = demo.control(request(demo.state(), qty))
        assert refused["orders"][-1]["reason"] == "INSUFFICIENT_SHARES"
        assert economics(refused) == economics(reduced) and journal(demo) == before
        done = demo.control(request(refused, qty-part))
        assert account(done, ccy)["shares"] == 0 and account(done, ccy)["cash_minor"] == 999700
        assert done["fills"][-1]["price_minor"] == last_price
        assert [f.get("side", "BUY") for f in done["fills"]] == ["BUY", "SELL", "SELL"]
        assert len({f["execution_id"] for f in done["fills"]}) == len(done["quotes"]) == 3
        metric, = done["metrics"]
        assert metric["net_minor"] == metric["realized_minor"] == -300
        assert (metric["fees_minor"], metric["closed_trades"], metric["win_rate_bps"]) == (300, 1, 0)
        before = journal(demo)
        original_file = path.stat()
        history = demo._load()["orders"]
        assert len(history) == 4 and done["logs"][-1]["code"] == "EXIT_FILLED"
        assert (history[-1]["side"], history[-1]["status"]) == ("SELL", "FILLED")
        assert refused["exit_id"] and refused["exit_id"] == history[-1]["exit_id"]
        assert isinstance(done["exit_id"], str) and done["exit_id"]
        assert all(done["exit_id"] != row.get("exit_id") for row in history)

    with ExitStack() as session:
        # Recovery runs inside __init__. Count even a caught attempt, leaving history verification intact.
        with ExitStack() as monitor:
            calls = [monitor.enter_context(patch.object(target, name, side_effect=AssertionError(name)))
                     for target, name in ((broker.Simulator, "execute"), (broker.Source, "submit"),
                                          (broker.Source, "match"), (Gateway, "submit"), (Gateway, "match"),
                                          (exits, "execute"), (exits, "estimate"))]
            demo = session.enter_context(closing(Engine(path, db_mode="existing")))
            for call in calls:
                call.assert_not_called()

        assert samestat(original_file, path.stat())
        reopened = demo.state()
        assert reopened["status"] == "PAUSED" and reopened["logs"][-1]["code"] == "RECONCILED"
        assert dict(reopened, logs=reopened["logs"][:-1], exit_id=done["exit_id"]) == done
        assert demo._load()["orders"] == history and journal(demo) == before
        assert reopened["exit_id"] and reopened["exit_id"] != done["exit_id"]
        assert all(reopened["exit_id"] != row.get("exit_id") for row in history)
        for stale in (request(refused, qty - part), request(done, part)):
            with pytest.raises(ValueError, match="CONTROL_DENIED"):
                demo.control(stale)
            assert demo.state() == reopened and journal(demo) == before

        for row in demo._load()["orders"]:
            if row["status"] == "FILLED":
                demo.redeliver(row["order_id"], row["callback"].encode())
        assert journal(demo) == before and economics(demo.state()) == economics(done)
        empty = demo.control(request(demo.state(), part))
        assert empty["orders"][-1]["reason"] == "NO_POSITION"
        assert journal(demo) == before and economics(empty) == economics(done)
    with closing(Engine(path)) as demo:
        assert journal(demo) == before and economics(demo.state()) == economics(done)


@pytest.mark.parametrize("route,qty,profit", [("US-S", 20, 160), ("HK-S", 200, 5800)])
def test_full_exit(tmp_path, route, qty, profit):
    with closing(Engine(tmp_path / "full.db")) as demo:
        s = pause(demo, route=route, qty=qty)
        closed = demo.control(request(s, qty))
        metric, = closed["metrics"]
        assert metric["net_minor"] == metric["realized_minor"] == profit
        assert (metric["fees_minor"], metric["closed_trades"], metric["win_rate_bps"]) == (200, 1, 10000)
        demo.control(dict(action="start", config=closed["config"]))
        for _ in range(4):
            demo.tick()
        assert demo.state()["status"] == "COMPLETE"
        assert demo.state()["fills"] == closed["fills"]


@pytest.mark.parametrize("changes,qty,reason", [
    (dict(min_move_bps=102), 1, "NO_POSITION"),
    ({}, 11, "INSUFFICIENT_SHARES"),
    (dict(max_order_minor=10000), 10, "LIMIT_EXCEEDED"),
    (dict(frames=5, stop_loss_bps=700), 1, "NO_NEXT_QUOTE"),
])
def test_refuse_before_match(tmp_path, monkeypatch, changes, qty, reason):
    with closing(Engine(tmp_path / "denied.db")) as demo:
        s = pause(demo, **changes)
        original = journal(demo)
        monkeypatch.setattr(exits, "execute", lambda *_: pytest.fail("unexpected match"))
        result = demo.control(request(s, qty))
        row = demo._load()["orders"][-1]
        assert (row["status"], row["reason"]) == ("REJECTED", reason)
        assert not {"attempt", "callback", "reserved_shares"}.intersection(row)
        assert economics(result) == economics(s) and journal(demo) == original


@pytest.mark.parametrize("cut", ["READY", "ATTEMPTED", "CONFIRMED"])
def test_exit_restart(tmp_path, monkeypatch, cut):
    path = tmp_path / "restart.db"

    def interrupted(*args):
        raise SystemExit

    with closing(Engine(path)) as demo, monkeypatch.context() as patch:
        s = pause(demo)
        original = request(s, 4)
        target, name = {"READY": (exits, "claim"), "ATTEMPTED": (exits, "execute"),
                        "CONFIRMED": (demo, "_mark")}[cut]
        patch.setattr(target, name, interrupted)
        with pytest.raises(SystemExit):
            demo.control(original)
        assert demo.state()["orders"][-1]["status"] == cut
        assert account(demo.state())["reserved_shares"] == 4
        assert demo.state()["fills"] == s["fills"]
        before = journal(demo)

    monkeypatch.setattr(exits, "execute", lambda *_: pytest.fail("resend"))
    for _ in range(2):
        with closing(Engine(path)) as demo:
            state = demo.state()
            with pytest.raises(ValueError, match="CONTROL_DENIED"):
                demo.control(original)
            if cut == "CONFIRMED":
                assert state["status"] == "PAUSED" and state["orders"][-1]["status"] == "FILLED"
                assert account(state)["shares"] == 6 and account(state)["reserved_shares"] == 0
                assert len(state["fills"]) == 2 and journal(demo)[0] == before[0] + 2
            else:
                assert state["status"] == "REVIEW" and state["allowed_actions"] == []
                assert account(state)["shares"] == 10 and account(state)["reserved_shares"] == 4
                assert state["fills"] == s["fills"] and journal(demo) == before


@pytest.mark.parametrize("reason", ["STOP", "STOP_LOSS"])
def test_stop_keeps_remainder(tmp_path, reason):
    with closing(Engine(tmp_path / "stop.db")) as demo:
        partial = demo.control(request(pause(demo), 4))
        demo.control({"action": "start", "config": partial["config"]})
        demo.tick()
        assert demo.state()["status"] == "RUNNING"
        paused = demo.control({"action": "pause"})
        if reason == "STOP":
            stopped = demo.control({"action": "stop"})
        else:
            stopped = demo.control(request(paused, 6))
        assert stopped["stop_reason"] == reason and stopped["allowed_actions"] == []
        with pytest.raises(ValueError, match="CONTROL_DENIED"):
            demo.control(request(paused, 6))
        assert account(stopped)["shares"] == 6 and stopped["fills"] == partial["fills"]
        assert stopped["orders"] == partial["orders"]


def test_exit_callback_conflict_and_missing_receipt(tmp_path, monkeypatch):
    path = tmp_path / "evidence.db"
    with closing(Engine(path)) as demo:
        reduced = demo.control(request(pause(demo), 4))
        row = demo._load()["orders"][-1]
        before = journal(demo)
        with pytest.raises(ValueError, match="CALLBACK_MISMATCH"):
            demo.redeliver(row["order_id"], row["callback"].encode() + b" ")
        assert demo.state()["status"] == "REVIEW" and journal(demo) == before
        assert economics(demo.state()) == economics(reduced)
        with demo._write():
            s = demo._load()
            s["orders"][-1]["callback"] = "{}"
            demo._save(s)
    monkeypatch.setattr(exits, "execute", lambda *_: pytest.fail("recreated fill"))
    with pytest.raises(ValueError, match="EXIT_MISMATCH"):
        Engine(path)


def test_exit_requires_current_snapshot_and_lot(tmp_path):
    with closing(Engine(tmp_path / "lot.db")) as demo:
        old = pause(demo, route="HK-S", qty=200)
        current = demo.control(dict(action="configure", base_config=old["config"],
                                    config=dict(old["config"], max_shares=100)))
        for command in (request(old, 100), request(current, True), request(current, -100),
                        request(current, 1), dict(request(current, 100), price_minor=2050)):
            with pytest.raises(ValueError, match="CONTROL_DENIED"):
                demo.control(command)
            assert demo.state() == current
        result = demo.control(request(current, 200))
        assert result["orders"][-1]["reason"] == "LIMIT_EXCEEDED"
        assert economics(result) == economics(current)


def test_exit_lost_match_result(tmp_path, monkeypatch):
    path = tmp_path / "unknown.db"
    matches = []
    match = exits.estimate

    def lost(*args):
        matches.append(match(*args))
        raise TimeoutError("NO_RECEIPT")

    monkeypatch.setattr(exits, "estimate", lost)
    with closing(Engine(path)) as demo:
        before = pause(demo)
        original = request(before, 4)
        with pytest.raises(ExitUnconfirmed) as error:
            demo.control(original)
        assert isinstance(error.value.__cause__, TimeoutError)
        assert demo.state()["status"] == "REVIEW"
    with closing(Engine(path)) as demo:
        state = demo.state()
        assert state["status"] == "REVIEW" and state["allowed_actions"] == []
        assert account(state)["reserved_shares"] == 4 and account(state)["shares"] == 10
        assert state["fills"] == before["fills"]
        with pytest.raises(ValueError, match="CONTROL_DENIED"):
            demo.control(original)
    assert len(matches) == 1 and matches[0][0].shares == -4


def test_exit_different_quote_same_economics(tmp_path, monkeypatch):
    from dataclasses import replace

    match = exits.estimate

    def swapped(*args):
        trade, reason = match(*args)
        return replace(trade, quote="another-frame"), reason

    with closing(Engine(tmp_path / "other.db")) as demo:
        s = pause(demo)
        before = journal(demo)
        monkeypatch.setattr(exits, "estimate", swapped)
        with pytest.raises(ExitUnconfirmed) as error:
            demo.control(request(s, 4))
        assert str(error.value.__cause__) == "EXIT_MATCH_MISMATCH"
        review = demo.state()
        assert review["status"] == "REVIEW" and account(review)["reserved_shares"] == 4
        assert review["orders"][-1]["status"] == "ATTEMPTED"
        assert review["fills"] == s["fills"] and journal(demo) == before
