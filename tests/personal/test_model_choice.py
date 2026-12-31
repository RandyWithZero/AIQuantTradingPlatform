"""A changed model can affect the next observation, never recreate an opening."""

from contextlib import ExitStack, closing, contextmanager
from os.path import samestat
from unittest.mock import call, patch

import pytest

from backend.backtest import personal as feed
from backend.personal import broker, engine
from backend.simulator.markets.gateway import Gateway
from test_demo import OPENING_CASES, check_config_conflict, committed_opening, desk, start, tick_opening


@contextmanager
def no_execution():
    # Include construction and count even calls caught by the recovering engine.
    with ExitStack() as stack:
        calls = [stack.enter_context(patch.object(target, name, side_effect=AssertionError(name)))
                 for target, name in ((broker.Simulator, "issue"), (broker.Simulator, "claim"),
                                      (broker.Simulator, "execute"), (broker.Source, "submit"),
                                      (broker.Source, "match"), (Gateway, "submit"), (Gateway, "match"),
                                      (engine.exits, "execute"), (engine.exits, "estimate"),
                                      (engine.book, "post"))]
        yield
        for call in calls:
            call.assert_not_called()


@pytest.mark.parametrize("route,currency,qty,price,at", OPENING_CASES, ids=["US-S", "HK-S"])
@pytest.mark.parametrize("original,selected", [("offline", "hold_only"), ("hold_only", "offline")])
def test_switch_model_and_reopen(tmp_path, route, currency, qty, price, at, original, selected):
    path = tmp_path / "model.db"
    initial = dict(engine.DEFAULT, route=route, qty=qty, model=original, min_move_bps=101)
    changed = dict(initial, model=selected)
    with closing(engine.Engine(path, db_mode="new")) as demo:
        assert demo.state()["config"]["model"] == "offline"
        demo.control(dict(action="configure", base_config=engine.DEFAULT, config=initial))
        identity = path.stat()

    with closing(engine.Engine(path, db_mode="existing")) as demo:
        assert samestat(identity, path.stat())
        saved = demo.control(dict(action="start", config=initial))
        assert saved["config"] == initial and saved["first_frame"] is None
        demo.tick()
        paused = demo.control(dict(action="pause"))
        history, ledger, postings = committed_opening(path)
        buy = original == "offline"
        first = dict(route=route, currency=currency, at=at, price_minor=price,
                     reference_minor=990 if route == "US-S" else 1980, min_move_bps=101,
                     model=original, action="BUY" if buy else "HOLD")
        assert history["first_frame"] == paused["first_frame"] == first
        assert [p[0] for p in postings] == (["BUY", "MARK"] if buy else ["MARK"])
        assert len(history["orders"]) == len(ledger["fills"]) == int(buy)
        if buy:
            assert history["orders"][0]["config"] == initial
            assert history["orders"][0]["status"] == "FILLED"

        with no_execution(), patch.object(feed, "predict", wraps=feed.predict) as predict:
            reply = demo.control(dict(action="configure", base_config=paused["config"], config=changed))
            assert reply["first_frame"] == first and reply["config"] == changed
            assert demo.replay_config() == changed
            predict.assert_not_called()

    with no_execution(), patch.object(feed, "predict", wraps=feed.predict) as predict:
        with closing(engine.Engine(path, db_mode="existing")) as reopened:
            assert samestat(identity, path.stat())
            state = reopened.state()
            assert state["status"] == "PAUSED" and state["logs"][-1]["code"] == "RECONCILED"
            assert state["config"] == reopened.replay_config() == changed
            assert state["first_frame"] == first
            restored, reread, rows = committed_opening(path)
            assert restored["config"] == changed and restored["first_frame"] == first
            assert restored["orders"] == history["orders"] and (reread, rows) == (ledger, postings)
            predict.assert_not_called()
            reopened.control(dict(action="start", config=changed))
            reopened.tick()
            predict.assert_called_once_with(route, 1, dict(model=selected, min_move_bps=101))
            later = reopened.state()
            assert later["first_frame"] == first and len(later["quotes"]) == 2
            assert later["accounts"] == paused["accounts"] and later["fills"] == paused["fills"]
            assert later["orders"] == paused["orders"]
            if buy:
                # The new hold-only model cannot disable the existing position's stop.
                reopened.tick()
                reopened.tick()
                stopped = reopened.state()
                assert (stopped["status"], stopped["stop_reason"]) == ("STOPPED", "STOP_LOSS")
                assert stopped["accounts"] == paused["accounts"] and stopped["orders"] == paused["orders"]
                assert stopped["first_frame"] == first and stopped["fills"] == paused["fills"]


@pytest.mark.parametrize("target,field,value,error", [
    ("config", "route", "US-S", "QUOTE_ROUTE_MISMATCH"),
    ("legacy", "route", "US-S", "QUOTE_ROUTE_MISMATCH"),
    ("first_frame", "route", "US-S", "OPENING_ROUTE_MISMATCH"),
    ("first_frame", "currency", "USD", "OPENING_ROUTE_MISMATCH"),
])
def test_reopen_rejects_misbound_hold(tmp_path, target, field, value, error):
    path = tmp_path / "hold.db"
    with closing(engine.Engine(path, db_mode="new")) as demo:
        start(demo, route="HK-S", qty=200, model="hold_only", min_move_bps=101)
        demo.tick()
        paused = demo.control(dict(action="pause"))
        demo.control(dict(action="configure", base_config=paused["config"],
                          config=dict(paused["config"], model="offline")))
        with demo._write():
            state = demo._load()
            assert state["first_frame"]["action"] == "HOLD"
            if target == "legacy":
                del state["first_frame"]
                target = "config"
            state[target][field] = value
            demo._save(state)

    before = committed_opening(path)
    history, ledger, rows = before
    assert history["status"] == "PAUSED" and history["config"]["model"] == "offline"
    assert history["orders"] == ledger["fills"] == []
    quote, = history["quotes"]
    assert quote["route"] == "HK-S" and rows == [("MARK", quote, 0, 0, 0)]
    assert_reopen_denied(path, before, error)


def assert_reopen_denied(path, before, error):
    with no_execution(), ExitStack() as stack:
        writes = [stack.enter_context(patch.object(target, name, side_effect=AssertionError(name)))
                  for target, name in ((engine.Engine, "_book"), (engine.book, "mark"),
                                       (engine, "record"), (engine.Engine, "_save"))]
        with pytest.raises(ValueError, match=error):
            with closing(engine.Engine(path, db_mode="existing")):
                pytest.fail("misbound opening was accepted")
        for write in writes:
            write.assert_not_called()
    assert committed_opening(path) == before


@pytest.mark.parametrize("route,currency,qty,price,at", OPENING_CASES, ids=["US-S", "HK-S"])
@pytest.mark.parametrize("stage", ["HOLD", "REJECTED", "FILLED", "READY", "ATTEMPTED", "CONFIRMED"])
@pytest.mark.parametrize("field", ["at", "price_minor"])
def test_opening_quote_mismatch(tmp_path, route, currency, qty, price, at, stage, field):
    path = tmp_path / "opening.db"
    quote = dict(route=route, at=at, price_minor=price)
    cuts = {"READY": (engine.Simulator, "claim"), "ATTEMPTED": (engine.Simulator, "execute"),
            "CONFIRMED": (engine.Engine, "_book")}
    wrong_at = at.replace(".000Z", ".001Z")
    with closing(engine.Engine(path, db_mode="new")) as demo:
        start(demo, route=route, qty=qty, model="hold_only" if stage == "HOLD" else "offline",
              max_order_minor=qty * price - int(stage == "REJECTED"))
        if stage in cuts:
            with patch.object(*cuts[stage], side_effect=SystemExit), pytest.raises(SystemExit):
                demo.tick()
        elif stage == "FILLED":
            # Even the actual delayed fill time is wrong for the original quote.
            wrong_at = tick_opening(demo, route, at, 4999)
        else:
            demo.tick()

        history, ledger, rows = committed_opening(path)
        first = history["first_frame"]
        assert first["currency"] == currency and first["at"] == at and first["price_minor"] == price
        assert history["quotes"] == ([] if stage in cuts else [quote])
        assert [r[1] for r in rows if r[0] == "MARK"] == history["quotes"]
        if stage == "HOLD":
            assert first["action"] == "HOLD" and not history["orders"]
        else:
            order, = history["orders"]
            assert first["action"] == "BUY" and order["status"] == stage
            assert all(order[key] == value for key, value in quote.items())
        if stage == "FILLED":
            assert ledger["fills"][0]["at"] == wrong_at != at
        elif stage in cuts:
            assert ledger["fills"] == rows == []
        changed = wrong_at if field == "at" else price + (1 if route == "US-S" else 5)
        assert changed != first[field]
        with demo._write():
            state = demo._load()
            state["first_frame"][field] = changed
            demo._save(state)

    before = committed_opening(path)
    assert before == (dict(history, first_frame={**first, field: changed}), ledger, rows)
    assert_reopen_denied(path, before, "OPENING_QUOTE_MISMATCH")


@pytest.mark.parametrize("route,currency,qty,price,at", OPENING_CASES, ids=["US-S", "HK-S"])
@pytest.mark.parametrize("cut,status", [("claim", "READY"), ("execute", "ATTEMPTED")])
@pytest.mark.parametrize("legacy", [False, True], ids=["first-frame", "legacy"])
@pytest.mark.parametrize("wrong", [False, True], ids=["same", "wrong"])
def test_pending_buy_currency(tmp_path, route, currency, qty, price, at, cut, status, legacy, wrong):
    path = tmp_path / "pending.db"
    other = "HKD" if currency == "USD" else "USD"
    with closing(engine.Engine(path, db_mode="new")) as demo:
        start(demo, route=route, qty=qty)
        with patch.object(engine.Simulator, cut, side_effect=SystemExit), pytest.raises(SystemExit):
            demo.tick()
        if legacy:
            with demo._write():
                state = demo._load()
                del state["first_frame"]
                demo._save(state)
        history, ledger, rows = committed_opening(path)
        order, = history["orders"]
        assert ("first_frame" not in history) == legacy
        if not legacy:
            assert history["first_frame"]["currency"] == currency
        assert order["status"] == status and order["currency"] == currency
        assert order["route"] == order["config"]["route"] == history["config"]["route"] == route
        assert order["at"] == at and order["state"]["reserved"] == qty * price
        assert history["quotes"] == ledger["fills"] == rows == []
        if wrong:
            with demo._write():
                state = demo._load()
                state["orders"][0]["currency"] = other
                demo._save(state)

    if wrong:
        before = committed_opening(path)
        assert before == (dict(history, orders=[dict(order, currency=other)]), ledger, rows)
        assert_reopen_denied(path, before, "BUY_CURRENCY_MISMATCH")
    else:
        with no_execution(), closing(engine.Engine(path, db_mode="existing")) as reopened:
            state = reopened.state()
            assert state["status"] == "REVIEW" and state["allowed_actions"] == []
            assert state["first_frame"] == history.get("first_frame")
            reserved = {a["currency"]: a["reserved_minor"] for a in state["accounts"]}
            assert reserved == {currency: qty * price, other: 0}
        restored, reread, postings = committed_opening(path)
        assert restored["orders"] == [order] and (reread, postings) == (ledger, rows)


@pytest.mark.parametrize("route,currency,qty,price,at", OPENING_CASES, ids=["US-S", "HK-S"])
def test_http_legacy_threshold_restart(tmp_path, route, currency, qty, price, at):
    path = tmp_path / "demo.db"
    legacy = dict(engine.DEFAULT, route=route, qty=qty)
    del legacy["min_move_bps"]
    changed = dict(legacy, min_move_bps=102)
    quote = dict(route=route, at=at, price_minor=price)
    first = dict(quote, currency=currency, model="offline", action="BUY", min_move_bps=0,
                 reference_minor=990 if route == "US-S" else 1980)
    with desk(tmp_path) as (demo, exchange):
        # Omit the threshold before opening so the original grant binds seven fields.
        with demo._write():
            old = demo._load()
            old["config"] = legacy
            demo._save(old)
        identity = path.stat()
        code, initial = exchange("GET", "/api/state")
        assert code == 200 and initial["config"] == legacy and len(legacy) == 7
        code, running = exchange("POST", "/api/control", dict(action="start", config=initial["config"]))
        assert code == 200 and running["status"] == "RUNNING" and running["config"] == legacy
        demo.tick()
        code, paused = exchange("POST", "/api/control", dict(action="pause"))
        assert code == 200 and paused["status"] == "PAUSED" and paused["config"] == legacy
        history, ledger, entries = committed_opening(path)
        assert paused["first_frame"] == history["first_frame"] == first
        assert paused["quotes"] == history["quotes"] == [quote]
        order, = history["orders"]
        assert order["status"] == "FILLED" and order["config"] == history["config"] == legacy
        fill, = ledger["fills"]
        assert fill["order_id"] == order["order_id"] and fill["fee_minor"] == 100
        assert entries == [("BUY", fill, qty * price, 100, qty * price + 100), ("MARK", quote, 0, 0, 0)]

        command = dict(action="configure", base_config=paused["config"], config=changed)
        with no_execution():
            code, saved = exchange("POST", "/api/control", command)
            assert code == 200 and saved["config"] == changed and saved["first_frame"] == first
            committed, book, rows = committed_opening(path)
            assert committed["config"] == changed and committed["first_frame"] == first
            assert committed["quotes"] == [quote] and committed["orders"] == [order]
            assert (book, rows) == (ledger, entries)
            check_config_conflict(demo, exchange, path, command, saved)

    prediction = patch.object(feed, "predict", wraps=feed.predict)
    with no_execution(), prediction as predict, desk(tmp_path) as (reopened, exchange):
        assert samestat(identity, path.stat())
        code, restored = exchange("GET", "/api/state")
        assert code == 200 and restored["logs"][-1]["code"] == "RECONCILED"
        assert dict(restored, logs=restored["logs"][:-1], exit_id=saved["exit_id"]) == saved
        recovered, book, rows = committed_opening(path)
        assert recovered["config"] == changed and recovered["first_frame"] == first
        assert recovered["orders"] == [order] and (book, rows) == (ledger, entries)
        code, resumed = exchange("POST", "/api/control", dict(action="start", config=restored["config"]))
        assert code == 200 and resumed["status"] == "RUNNING" and resumed["quotes"] == [quote]
        predict.assert_not_called()

        # A skipped slot can still trigger the stop and leave a self-consistent journal.
        minute, prices = {
            "US-S": ("13:30", (1020, 990, 950)),
            "HK-S": ("05:00", (2040, 1980, 1900)),
        }[route]
        quotes, marks, predictions = [quote], [], []
        for index, expected_price in enumerate(prices, start=1):
            tick = dict(route=route, at=f"2026-03-09T{minute}:{index:02d}.000Z", price_minor=expected_price)
            quotes.append(tick)
            marks.append(("MARK", tick, 0, 0, 0))
            predictions.append(call(route, index, dict(model="offline", min_move_bps=102)))
            reopened.tick()
            assert predict.call_args_list == predictions
            after, book, rows = committed_opening(path)
            assert after["quotes"] == quotes and rows == entries + marks
            expected = ("STOPPED", "STOP_LOSS") if index == 3 else ("RUNNING", None)
            assert (after["status"], after["stop_reason"]) == expected
            assert after["config"] == changed and after["first_frame"] == first and after["orders"] == [order]
            assert book["fills"] == [fill] and book["accounts"] == ledger["accounts"]
            assert book["metrics"][0]["fees_minor"] == 100


def test_legacy_model_only_defaults_on_read(tmp_path):
    path = tmp_path / "legacy.db"
    with closing(engine.Engine(path, db_mode="new")) as demo:
        missing = dict(engine.DEFAULT)
        del missing["model"]
        with no_execution(), pytest.raises(ValueError, match="INVALID_CONFIG"):
            demo.control(dict(action="configure", base_config=engine.DEFAULT, config=missing))
        with demo._write():
            old = demo._load()
            del old["config"]["model"], old["config"]["min_move_bps"]
            demo._save(old)
    with closing(engine.Engine(path, db_mode="existing")) as demo:
        assert demo.state()["config"]["model"] == "offline"
        assert demo.replay_config() == engine.DEFAULT
        demo.control(dict(action="start", config=demo.state()["config"]))
        demo.tick()
        first = demo.state()["first_frame"]
        assert (first["model"], first["min_move_bps"], first["action"]) == ("offline", 0, "BUY")


@pytest.mark.parametrize("bad", [None, "", "remote", False, ["offline"], {"model": "offline"}])
def test_invalid_model_never_falls_back(tmp_path, bad):
    path = tmp_path / "bad.db"
    with no_execution(), closing(engine.Engine(path, db_mode="new")) as demo:
        before = committed_opening(path)
        with pytest.raises(ValueError, match="INVALID_CONFIG"):
            demo.control(dict(action="configure", base_config=engine.DEFAULT, config=dict(engine.DEFAULT, model=bad)))
        assert committed_opening(path) == before
        with demo._write():
            state = demo._load()
            state["config"]["model"] = bad
            demo._save(state)
    invalid = committed_opening(path)
    with no_execution(), pytest.raises(ValueError, match="INVALID_CONFIG"):
        with closing(engine.Engine(path, db_mode="existing")):
            pytest.fail("invalid stored selection was accepted")
    assert committed_opening(path) == invalid


@pytest.mark.parametrize("action", ["BUY", "HOLD"])
def test_reopen_rejects_misattributed_buy(tmp_path, action):
    path = tmp_path / "history.db"
    with closing(engine.Engine(path, db_mode="new")) as demo:
        demo.control(dict(action="start", config=engine.DEFAULT))
        demo.tick()
        paused = demo.control(dict(action="pause"))
        demo.control(dict(action="configure", base_config=paused["config"],
                          config=dict(engine.DEFAULT, model="hold_only")))
        with demo._write():
            state = demo._load()
            # Even a sealed HOLD consistent with the new model contradicts the original BUY.
            state["first_frame"].update(model="hold_only", action=action)
            demo._save(state)
    before = committed_opening(path)
    with no_execution(), pytest.raises(ValueError, match="OPENING_MODEL_MISMATCH"):
        with closing(engine.Engine(path, db_mode="existing")):
            pytest.fail("misattributed opening was accepted")
    assert committed_opening(path) == before
