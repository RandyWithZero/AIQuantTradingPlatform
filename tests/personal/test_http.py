"""Serial, isolated loopback checks. Each writer owns the real CLI and one SQLite file."""
import json
import select
import signal
import sqlite3
import subprocess
import sys
import time
from contextlib import ExitStack, closing, contextmanager
from hashlib import sha256
from http.client import HTTPConnection
from os.path import samestat
from pathlib import Path
from secrets import token_hex
from unittest.mock import patch

import pytest

from backend.core import personal as book
from backend.data.outbox import digest
from backend.personal import exits
from backend.personal.__main__ import HOST, ORIGIN, PORT
from personal_evidence import QUERIES, data_version


def service_command(path, db_mode=None):
    command = [sys.executable, "-B", "-m", "backend.personal", "--api-only", "--db", str(path)]
    if db_mode is not None:
        command.extend(["--db-mode", db_mode])
    return command


@contextmanager
def service(path, db_mode=None):
    command = service_command(path, db_mode)
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE) as child:
        try:
            # A busy port must fail startup, never send controls to another listener.
            assert select.select([child.stdout], [], [], 15)[0], "service startup timed out"
            assert child.stdout.readline() == f"SIMULATOR/A  {ORIGIN}/\n".encode()
            assert child.poll() is None
            yield
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
                    raise
        assert child.returncode == -signal.SIGTERM


def exchange(command=None, *, expected=200, path=None):
    method = "GET" if command is None else "POST"
    if path is None:
        path = "/api/state" if command is None else "/api/control"
    headers = {"Origin": ORIGIN, "Content-Type": "application/json"}
    with closing(HTTPConnection(HOST, PORT, timeout=5)) as conn:
        conn.request(method, path, None if command is None else json.dumps(command), headers)
        response = conn.getresponse()
        assert response.status == expected
        assert response.getheader("Cache-Control") == "no-store"
        return json.loads(response.read())


def wait_for_fill_or_stop(reason):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        state = exchange()
        if reason == "STOP_LOSS" and state["status"] == "STOPPED":
            return state
        assert state["status"] == "RUNNING"
        if reason == "PAUSE" and state["fills"]:
            paused = exchange({"action": "pause"})
            assert paused["fills"] == state["fills"]
            assert len(paused["quotes"]) == 1, "missed the first-frame pause"
            return paused
        if reason == "STOP" and state["fills"]:
            order, = state["orders"]
            fill, = state["fills"]
            assert order["status"] == "FILLED" and order["order_id"] == fill["order_id"]
            assert fill["qty"] == 10
            stopped = exchange({"action": "stop"})
            assert stopped["fills"] == state["fills"]
            assert stopped["quotes"][:len(state["quotes"])] == state["quotes"]
            return stopped
        time.sleep(0.1)
    pytest.fail(f"no {reason} observation within deadline")


def check_fence(stopped):
    assert stopped["status"] == "STOPPED" and stopped["allowed_actions"] == []
    assert exchange() == stopped
    for command in ({"action": "start", "config": stopped["config"]},
                    {"action": "configure", "base_config": stopped["config"], "config": stopped["config"]},
                    {"action": "pause"}, {"action": "stop"}):
        assert exchange(command, expected=400) == {"error": "CONTROL_DENIED"}
    # Cross a full automatic step without relying on the UI to suppress controls.
    time.sleep(2.1)
    assert exchange() == stopped


def read_evidence(db, state):
    """Read the original OMS evidence and postings without opening another writer."""
    db.execute("BEGIN")
    (oms_id, raw, seal), = db.execute(QUERIES["demo"])
    oms = json.loads(raw)
    assert digest(oms) == seal
    for field in ("status", "stop_reason", "config", "quotes", "logs"):
        assert oms[field] == state[field]
    (book_id, _, revision, fingerprint), = db.execute(QUERIES["core_book"])
    assert oms_id == book_id == 1
    head = revision, fingerprint
    journal = db.execute(QUERIES["core_journal"]).fetchall()
    assert head[0] == len(journal)
    return oms, head, journal


def durable(path, stopped):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        oms, head, journal = read_evidence(db, stopped)
    if not stopped["fills"]:
        assert not oms["orders"] and not journal
    else:
        original, = oms["orders"]
        fill, = stopped["fills"]
        assert original["order_id"] == fill["order_id"]
        assert original["execution_id"] == fill["execution_id"]
        assert original["state"]["reserved"] == 0
        assert [original["counts"][key] for key in ("calls", "submissions", "acceptances", "fills")] == [1]*4
        assert [row[1] for row in journal] == ["BUY"] + ["MARK"] * len(stopped["quotes"])
        assert json.loads(journal[0][2]) == fill
        assert [json.loads(row[2]) for row in journal[1:]] == stopped["quotes"]
    return oms["orders"], head, journal


def durable_exit(path, state, command):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        oms, head, journal = read_evidence(db, state)
        ledger = book.snapshot(db)
    assert oms["exit_id"] == state["exit_id"]
    buy, sale = oms["orders"]
    assert buy["state"]["reserved"] == sale["reserved_shares"] == 0
    assert (sale["side"], sale["status"], sale["exit_id"], sale["qty"]) == (
        "SELL", "FILLED", command["exit_id"], command["qty"])
    assert sale["key"] == digest(["SIMULATOR", "A", "SELL", command["exit_id"]])
    assert sale["order_id"] == "I" + sale["key"]
    assert [row[1] for row in journal] == ["BUY", "MARK", "SELL", "MARK"]
    assert [json.loads(row[2]) for row in journal[1::2]] == state["quotes"]
    assert ledger["fills"] == state["fills"] == [json.loads(row[2]) for row in journal[::2]]
    opening, sold = ledger["fills"]
    assert (opening["order_id"], opening["execution_id"]) == (buy["order_id"], buy["execution_id"])
    assert [buy["counts"][key] for key in ("calls", "submissions", "acceptances", "fills")] == [1]*4
    assert sold == exits.verified_fill(sale)
    assert ledger["metrics"] == state["metrics"]
    assert all(a["reserved_minor"] == a["reserved_shares"] == 0 for a in state["accounts"])
    assert ledger["accounts"] == [{k: a[k] for k in ("currency", "shares", "cash_minor")}
                                  for a in state["accounts"]]
    return oms["orders"], head, journal


def state_bytes(*read_ids, expected=200):
    with closing(HTTPConnection(HOST, PORT, timeout=5)) as conn:
        conn.putrequest("GET", "/api/state")
        conn.putheader("Origin", ORIGIN)
        for read_id in read_ids:
            conn.putheader("X-State-Read", read_id)
        conn.endheaders()
        response = conn.getresponse()
        body = response.read()
        assert response.status == expected and response.getheader("Cache-Control") == "no-store"
        proof = response.getheader("X-State-Proof")
        if read_ids and expected == 200:
            assert proof == sha256(read_ids[0].encode("ascii") + body).hexdigest()
        else:
            assert proof is None
        return body, proof


def test_state_proof_same_snapshot(tmp_path):
    path = tmp_path / "desk.sqlite3"
    with service(path, "new"), closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        version = data_version(db)
        legacy, _ = state_bytes()
        assert json.loads(legacy)["status"] == "PAUSED"
        first, proof = state_bytes(token_hex(16))
        fresh, next_proof = state_bytes(token_hex(16))
        assert legacy == first == fresh and proof != next_proof
        for ids in [("",), ("a" * 31,), ("a" * 33,), ("A" * 32,), ("g" * 32,), ("a" * 32,) * 2]:
            assert state_bytes(*ids, expected=400) == (b"{}", None)
        assert data_version(db) == version


def test_state_proof_permissions_without_postings(tmp_path):
    path = tmp_path / "desk.sqlite3"
    with service(path, "new"):
        before, _ = state_bytes(token_hex(16))
        paused = json.loads(before)
        empty = durable(path, paused)
        assert empty[1][0] == 0
        receipt = exchange(dict(action="start", config=paused["config"]))
        after, _ = state_bytes(token_hex(16))
        running = json.loads(after)
        assert running == receipt and running["status"] == "RUNNING"
        assert durable(path, running) == empty
        assert paused["accounts"] == running["accounts"]
        assert paused["allowed_actions"] == ["configure", "start", "stop"]
        assert running["allowed_actions"] == ["pause", "stop"]


def test_state_proof_partial_exit(tmp_path):
    path = tmp_path / "desk.sqlite3"
    with service(path, "new"):
        exchange(dict(action="start", config=exchange()["config"]))
        paused = wait_for_fill_or_stop("PAUSE")
        before, _ = state_bytes(token_hex(16))
        assert json.loads(before) == paused
        _, head, journal = durable(path, paused)
        command = dict(action="exit", exit_id=paused["exit_id"], qty=4)
        receipt = exchange(command)
        read_id = token_hex(16)
        after, proof = state_bytes(read_id)
        reduced = json.loads(after)
        assert reduced == receipt and reduced["exit_id"] and reduced["exit_id"] != paused["exit_id"]
        assert proof != sha256(read_id.encode("ascii") + before).hexdigest()
        _, new_head, posted = durable_exit(path, reduced, command)
        assert (head[0], new_head[0]) == (2, 4) and posted[:2] == journal
        for state, qty, cash in [(paused, 10, 989900), (reduced, 6, 993872)]:
            usd, = [a for a in state["accounts"] if a["currency"] == "USD"]
            assert (usd["shares"], usd["cash_minor"]) == (qty, cash)


def assert_open_refused(path, db_mode, error):
    child = subprocess.run(service_command(path, db_mode), stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=15)
    assert child.returncode == 1 and child.stdout == b""
    assert child.stderr.splitlines()[-1].startswith(error)


def test_http_existing_requires_database(tmp_path):
    path = tmp_path / "missing.sqlite3"
    assert_open_refused(path, "existing", b"FileNotFoundError:")
    assert not list(tmp_path.iterdir())
    path.touch()
    assert_open_refused(path, "existing", b"ValueError: EMPTY_DATABASE")
    assert path.read_bytes() == b"" and list(tmp_path.iterdir()) == [path]


def test_http_new_preserves_existing_database(tmp_path):
    path = tmp_path / "desk.sqlite3"
    with service(path, "new"):
        stopped = exchange({"action": "stop"})
        assert stopped["status"] == "STOPPED"
    evidence = durable(path, stopped)
    original, contents = path.stat(), path.read_bytes()
    assert_open_refused(path, "new", b"FileExistsError:")
    after = path.stat()
    assert samestat(original, after) and after.st_mtime_ns == original.st_mtime_ns
    assert path.read_bytes() == contents and durable(path, stopped) == evidence


@pytest.mark.parametrize("route,ccy,qty,part,price,cash,realized", [
    ("US-S", "USD", 10, 4, 1018, 993872, -68),
    ("HK-S", "HKD", 200, 100, 2030, 802800, 2850),
], ids=["US-S", "HK-S"])
def test_http_partial_exit_restart(tmp_path, route, ccy, qty, part, price, cash, realized):
    path = tmp_path / "exit.sqlite3"
    with service(path, "new"):
        original_file = path.stat()
        initial = exchange()
        assert initial["status"] == "PAUSED" and not initial["orders"]
        assert (initial["environment"], initial["account_id"]) == ("SIMULATOR", "A")
        assert initial["live_enabled"] is initial["allow_options"] is False
        config = dict(initial["config"], route=route, qty=qty)
        setup = {"action": "configure", "base_config": initial["config"], "config": config}
        assert exchange(setup)["config"] == config
        assert exchange({"action": "start", "config": config})["status"] == "RUNNING"
        paused = wait_for_fill_or_stop("PAUSE")
        assert paused["status"] == "PAUSED" and "exit" in paused["allowed_actions"]
        opening, = paused["fills"]
        assert (opening["route"], opening["qty"], opening["fee_minor"]) == (route, qty, 100)
        command = {"action": "exit", "exit_id": paused["exit_id"], "qty": part}
        reduced = exchange(command)
        assert reduced["status"] == "PAUSED" and "exit" in reduced["allowed_actions"]
        assert reduced["exit_id"] and reduced["exit_id"] != command["exit_id"]
        buy, sale = reduced["orders"]
        assert buy == paused["orders"][0] and reduced["fills"][0] == opening
        assert (sale["side"], sale["status"], sale["exit_id"]) == ("SELL", "FILLED", command["exit_id"])
        sold = reduced["fills"][1]
        assert (sold["order_id"], sold["route"], sold["qty"], sold["price_minor"], sold["fee_minor"]) == (
            sale["order_id"], route, part, price, 100)
        assert dict(currency=ccy, shares=qty - part, cash_minor=cash,
                    reserved_minor=0, reserved_shares=0) in reduced["accounts"]
        metric, = reduced["metrics"]
        assert (metric["strategy"], metric["currency"]) == ("demo", ccy)
        assert (metric["fees_minor"], metric["realized_minor"]) == (200, realized)
        assert metric["closed_trades"] == 0 and metric["win_rate_bps"] is None
        evidence = durable_exit(path, reduced, command)

    # service waits for the first child to exit before the next writer can open this file.
    assert samestat(original_file, path.stat())
    assert durable_exit(path, reduced, command) == evidence
    with service(path, "existing"):
        assert samestat(original_file, path.stat())
        reopened = exchange()
        assert reopened["logs"][-1]["code"] == "RECONCILED"
        assert reopened["exit_id"] and reopened["exit_id"] not in (command["exit_id"], reduced["exit_id"])
        assert dict(reopened, logs=reopened["logs"][:-1], exit_id=reduced["exit_id"]) == reduced
        assert durable_exit(path, reopened, command) == evidence
        # Still paused with enough stock for the same quantity. Only the ID is stale.
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as observer:
            version, = observer.execute("PRAGMA data_version").fetchone()
            assert exchange(command, expected=400) == {"error": "CONTROL_DENIED"}
            assert exchange() == reopened
            assert observer.execute("PRAGMA data_version").fetchone() == (version,)
        assert durable_exit(path, reopened, command) == evidence
    assert samestat(original_file, path.stat())
    assert durable_exit(path, reopened, command) == evidence


@pytest.mark.parametrize("route,ccy,qty,minute,prices", [
    ("US-S", "USD", 10, "13:30", (1000, 1020, 990, 950, 940)),
    ("HK-S", "HKD", 200, "05:00", (2000, 2040, 1980, 1900, 1880)),
], ids=["US-S", "HK-S"])
@pytest.mark.parametrize("original,selected", [("offline", "hold_only"), ("hold_only", "offline")])
def test_http_switch_model_restart(tmp_path, route, ccy, qty, minute, prices, original, selected):
    path = tmp_path / "model.sqlite3"
    ticks = [dict(route=route, at=f"2026-03-09T{minute}:0{i}.000Z", price_minor=p)
             for i, p in enumerate(prices)]
    buy = original == "offline"
    first = dict(ticks[0], currency=ccy, model=original, action="BUY" if buy else "HOLD",
                 min_move_bps=101, reference_minor=990 if route == "US-S" else 1980)
    key = digest(["SIMULATOR", "A", "demo", route, first["at"]])
    fill = dict(ticks[0], strategy="demo", currency=ccy, qty=qty, fee_minor=100,
                order_id="I" + key, execution_id="X" + key)

    def observe(count, status):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            state = exchange()
            cursor = len(state["quotes"])
            assert cursor <= count and state["quotes"] == ticks[:cursor]
            if cursor == count and state["status"] == status:
                return state
            assert state["status"] == "RUNNING"
            time.sleep(0.1)
        pytest.fail(f"missed {status} at cursor {count}")

    def evidence(state):
        assert samestat(identity, path.stat())
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            oms, head, journal = read_evidence(db, state)
            ledger = book.snapshot(db)
        assert oms["first_frame"] == state["first_frame"] == first
        assert len(oms["orders"]) == len(state["orders"]) == int(buy)
        assert ledger["fills"] == state["fills"] == ([fill] if buy else [])
        assert [(row[1], json.loads(row[2])) for row in journal] == (
            [("BUY", f) for f in ledger["fills"]] + [("MARK", q) for q in state["quotes"]])
        assert ledger["accounts"] == [
            dict(currency=code, shares=qty, cash_minor=1_000_000 - qty * prices[0] - 100)
            if buy and code == ccy else dict(currency=code, shares=0, cash_minor=1_000_000)
            for code in ("USD", "HKD")]
        assert state["accounts"] == [dict(a, reserved_minor=0, reserved_shares=0) for a in ledger["accounts"]]
        assert ledger["metrics"] == state["metrics"] and len(state["metrics"]) == int(buy)
        if buy:
            order, = oms["orders"]
            assert order["config"] == config and order["state"]["reserved"] == 0
            assert order["execution_id"] == fill["execution_id"]
            assert [order["counts"][k] for k in ("calls", "submissions", "acceptances", "fills")] == [1]*4
            assert order["order_id"] == fill["order_id"] and order["status"] == "FILLED"
            assert state["orders"] == [dict(ticks[0], strategy="demo", currency=ccy, qty=qty,
                                            order_id=fill["order_id"], side="BUY", status="FILLED",
                                            decision_at=first["at"], exit_id=None, reason=None)]
            metric, = ledger["metrics"]
            assert (metric["strategy"], metric["currency"], metric["fees_minor"]) == ("demo", ccy, 100)
            assert metric["net_minor"] == qty * (state["quotes"][-1]["price_minor"] - prices[0]) - 100
        return oms["orders"], head, journal

    with service(path, "new"):
        identity = path.stat()
        initial = exchange()
        assert initial["status"] == "PAUSED" and initial["first_frame"] is None
        assert (initial["environment"], initial["account_id"]) == ("SIMULATOR", "A")
        assert initial["live_enabled"] is initial["allow_options"] is False
        config = dict(initial["config"], route=route, qty=qty, model=original,
                      min_move_bps=101, stop_loss_bps=500)
        changed = dict(config, model=selected)
        setup = {"action": "configure", "base_config": initial["config"], "config": config}
        assert exchange(setup)["config"] == config
        assert exchange({"action": "start", "config": config})["status"] == "RUNNING"
        observe(1, "RUNNING")  # HOLD has a MARK but no fill to wait for.
        paused = exchange({"action": "pause"})
        assert paused["status"] == "PAUSED" and paused["quotes"] == ticks[:1] and paused["config"] == config
        before = evidence(paused)
        saved = exchange({"action": "configure", "base_config": paused["config"], "config": changed})
        assert saved["config"] == changed and saved["logs"][-1]["code"] == "CONFIGURE"
        assert dict(saved, config=config, logs=saved["logs"][:-1], exit_id=paused["exit_id"]) == paused
        assert evidence(saved) == before

    assert evidence(saved) == before
    with service(path, "existing"):
        reopened = exchange()
        assert reopened["logs"][-1]["code"] == "RECONCILED"
        assert reopened["exit_id"] and reopened["exit_id"] != saved["exit_id"]
        assert dict(reopened, logs=reopened["logs"][:-1], exit_id=saved["exit_id"]) == saved
        assert evidence(reopened) == before
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as observer:
            version = data_version(observer)
            time.sleep(2.1)  # Cross one automatic step before explicitly resuming.
            assert exchange() == reopened and data_version(observer) == version
        resumed = exchange({"action": "start", "config": reopened["config"]})
        assert resumed["status"] == "RUNNING" and resumed["quotes"] == ticks[:1]
        second = observe(2, "RUNNING")
        final = observe(4, "STOPPED") if buy else observe(5, "COMPLETE")
        assert final["stop_reason"] == ("STOP_LOSS" if buy else None)
        for state in (resumed, second, final):
            assert state["config"] == changed and state["first_frame"] == first
            for field in ("orders", "fills", "accounts"):
                assert state[field] == paused[field]
    original_orders, _, prefix = before
    orders, _, journal = evidence(final)
    assert orders == original_orders and journal[:len(prefix)] == prefix


@pytest.mark.parametrize("reason", ["STOP", "STOP_LOSS"])
def test_http_stop_and_restart(tmp_path, reason):
    path = tmp_path / "desk.sqlite3"
    with service(path, "new"):
        original_file = path.stat()
        assert exchange(path="/", expected=404) == {}
        initial = exchange()
        assert initial["status"] == "PAUSED" and not initial["orders"]
        assert (initial["environment"], initial["account_id"]) == ("SIMULATOR", "A")
        assert initial["live_enabled"] is initial["allow_options"] is False
        assert exchange({"action": "start", "config": initial["config"]})["status"] == "RUNNING"
        stopped = wait_for_fill_or_stop(reason)
        assert stopped["stop_reason"] == stopped["logs"][-1]["code"] == reason
        assert stopped["valuation_invalid"] is False
        order, = stopped["orders"]
        fill, = stopped["fills"]
        assert order["status"] == "FILLED" and order["order_id"] == fill["order_id"]
        assert (fill["route"], fill["qty"], fill["price_minor"], fill["fee_minor"]) == ("US-S", 10, 1000, 100)
        assert dict(currency="USD", shares=10, cash_minor=989900, reserved_minor=0, reserved_shares=0) in stopped["accounts"]
        count = len(stopped["quotes"])
        assert count in ((1, 2, 3) if reason == "STOP" else (4,))
        assert stopped["quotes"] == [
            dict(route="US-S", at=f"2026-03-09T13:30:0{i}.000Z", price_minor=price)
            for i, price in enumerate((1000, 1020, 990, 950)[:count])
        ]
        metric, = stopped["metrics"]
        assert metric["fees_minor"] == 100 and metric["win_rate_bps"] is None
        assert metric["net_minor"] == 10 * stopped["quotes"][-1]["price_minor"] - 10100
        evidence = durable(path, stopped)
        check_fence(stopped)

    # The first writer has exited. Check its file and postings before recovery.
    assert samestat(original_file, path.stat())
    assert durable(path, stopped) == evidence
    with service(path, "existing"):
        assert samestat(original_file, path.stat())
        reopened = exchange()
        assert reopened["logs"][-1]["code"] == "RECONCILED"
        assert dict(reopened, logs=reopened["logs"][:-1]) == stopped
        assert durable(path, reopened) == evidence
        check_fence(reopened)
    assert samestat(original_file, path.stat())
    assert durable(path, reopened) == evidence


def test_http_stop_before_opening(tmp_path):
    # The one-order cap cannot explain zero orders when the first BUY is still due.
    path = tmp_path / "before.sqlite3"
    with service(path, "new"):
        initial = exchange()
        assert exchange({"action": "start", "config": initial["config"]})["status"] == "RUNNING"
        stopped = exchange({"action": "stop"})
        assert stopped["stop_reason"] == "STOP"
        assert not any(stopped[k] for k in ("orders", "fills", "quotes", "metrics"))
        assert stopped["accounts"] == [
            dict(currency=code, cash_minor=1000000, reserved_minor=0, shares=0, reserved_shares=0)
            for code in ("USD", "HKD")
        ]
        check_fence(stopped)
    durable(path, stopped)


def test_http_broker_reports_isolated(tmp_path):
    path = tmp_path / "reports.sqlite3"
    endpoint = "/api/broker-reports"
    stocks = [
        dict(contract_id="US-S", instrument_id="SYNTH", currency="USD",
             filled_shares=10, position_shares=17, fee_minor=125,
             match_status="MATCHED", limit_minor=1001, fill_price_minor=1000),
        dict(contract_id="HK-S", instrument_id="HK_SYNTH", currency="HKD",
             filled_shares=200, position_shares=300, fee_minor=230,
             match_status="MATCHED", limit_minor=2005, fill_price_minor=2000),
    ]
    options = [
        dict(contract_id=route, instrument_id=instrument, currency=currency, contracts=qty,
             multiplier=multiplier, shares_per_contract=shares, deliverable_shares=total,
             status="OPTIONS_DISABLED")
        for route, instrument, currency, qty, multiplier, shares, total in (
            ("US-C", "SYNTH-C10", "USD", 1, 100, 100, 100),
            ("US-P", "SYNTH-P12A", "USD", 3, 37, 75, 225),
            ("HK-C", "HK_SYNTH-C20", "HKD", 2, 50, 50, 100),
            ("HK-P", "HK_SYNTH-P18A", "HKD", 3, 40, 60, 180),
        )
    ]
    with service(path, "new"), closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as observer:
        before = exchange()
        assert before["status"] == "PAUSED"
        assert all(before[k] == [] for k in ("orders", "quotes", "fills", "metrics"))
        version = data_version(observer)
        original = durable(path, before)
        reports = exchange(path=endpoint)
        expected = dict(synthetic=True, connected=False, live_enabled=False, allow_options=False,
                        sources=[dict(source=source, stocks=stocks, options=options)
                                 for source in ("IBKR", "TIGER")])
        # Distinguish JSON flags from numeric 0/1, including one-contract quantities.
        assert json.dumps(reports, sort_keys=True) == json.dumps(expected, sort_keys=True)
        assert exchange(path=endpoint + "?source=IBKR", expected=404) == {}
        assert exchange({"action": "start"}, path=endpoint, expected=404) == {}
        assert exchange() == before
        assert durable(path, before) == original
        assert data_version(observer) == version


def backtest_config():
    return {"US-S": {"qty": 10, "min_move_bps": 0}, "HK-S": {"qty": 100, "min_move_bps": 0}}


@contextmanager
def backtest_reads_only(demo, *, refused):
    """Observe the request separately from control replies and scheduled ticks."""
    from backend.backtest import event_engine, offline

    statements = []
    with ExitStack() as checks:
        uri = Path(demo.file.name).as_uri() + "?mode=ro"
        observer = checks.enter_context(closing(sqlite3.connect(uri, uri=True)))
        version = data_version(observer)
        rows = [observer.execute(sql).fetchall() for sql in QUERIES.values()]
        demo.db.set_trace_callback(statements.append)
        checks.callback(demo.db.set_trace_callback, None)
        forbidden = [(book, "snapshot")]
        if refused:
            forbidden.extend([(offline, "run"), (event_engine, "_dependencies")])
        guards = [checks.enter_context(patch.object(obj, name, side_effect=AssertionError(name)))
                  for obj, name in forbidden]
        yield statements
        for guard in guards:
            guard.assert_not_called()
        assert not demo.db.in_transaction
        assert [observer.execute(sql).fetchall() for sql in QUERIES.values()] == rows
        assert data_version(observer) == version


@pytest.mark.parametrize("stop_status", [200, None, 400, 503],
                         ids=["queued-stop", "normal-tick", "denied-stop", "unconfirmed-stop"])
def test_http_offline_backtest_first_deadline(tmp_path, monkeypatch, stop_status):
    """Drive main's serial loop with two real queued requests and no wall-clock sleeps."""
    from http.server import HTTPServer
    from types import SimpleNamespace

    from backend.backtest import event_engine
    from backend.personal import __main__ as cli

    class Finished(Exception):
        pass

    now = 0.0
    loads = []

    def cold_import():
        nonlocal now
        loads.append(now)
        now = 2.1  # old path: even a failed import could outlast the first deadline
        raise event_engine.BacktestUnavailable()

    monkeypatch.setattr(event_engine, "_dependencies", cold_import)
    monkeypatch.setattr(cli, "time", SimpleNamespace(monotonic=lambda: now))
    path = tmp_path / "desk.db"
    monkeypatch.setattr(sys, "argv", ["desk", "--api-only", "--db", str(path), "--db-mode", "new"])
    with ExitStack() as clients:
        server = HTTPServer((HOST, 0), cli.Desk)
        handle = server.handle_request
        monkeypatch.setattr(cli, "HTTPServer", lambda address, handler: server)

        def queue(path, body):
            client = clients.enter_context(closing(HTTPConnection(*server.server_address, timeout=3)))
            headers = {"Host": cli.AUTHORITY, "Origin": ORIGIN, "Content-Type": "application/json"}
            client.request("POST", path, json.dumps(body), headers)
            return client

        def read_stop_evidence(observer):
            # The intentionally inconsistent book cannot pass read_evidence().
            (row_id, raw, seal), = observer.execute(QUERIES["demo"])
            state = json.loads(raw)
            assert row_id == 1 and digest(state) == seal
            assert state["orders"] == state["quotes"] == []
            assert observer.execute(QUERIES["core_journal"]).fetchall() == []
            head, = observer.execute(QUERIES["core_book"])
            return state, head

        def dispatch_stop(pending, command):
            engine = server.engine
            with patch.object(engine, "control", wraps=engine.control) as control, patch.object(
                    engine, "state", wraps=engine.state) as receipt:
                handle()
            control.assert_called_once_with(command)
            response = pending.getresponse()
            assert response.status == stop_status
            body = json.loads(response.read())
            if stop_status == 400:
                receipt.assert_not_called()
                assert body == {"error": "CONTROL_DENIED"}
                return
            receipt.assert_called_once_with()
            if stop_status == 503:
                assert body == {"error": "STOP_UNCONFIRMED"}
            else:
                assert body["status"] == "STOPPED" and body["stop_reason"] == "STOP"

        def requests():
            nonlocal now
            before = server.engine.state()
            start = queue("/api/control", dict(action="start", config=before["config"]))
            handle()
            assert json.loads(start.getresponse().read())["status"] == "RUNNING"
            yield
            assert server.timeout == 2
            if stop_status == 503:
                # Break only the book revision before the loop dispatches STOP.
                server.engine.db.execute("UPDATE core_book SET revision=revision+1 WHERE id=1")
                observer = clients.enter_context(closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)))
                running, broken_head = read_stop_evidence(observer)
                assert running["status"] == "RUNNING" and running["stop_reason"] is None
                with pytest.raises(ValueError, match="^INCOMPLETE_HISTORY$"):
                    book.snapshot(observer)
            now = 1.8
            report = queue("/api/backtest", backtest_config())
            now = 1.9
            if stop_status is not None:
                command = {"action": "stop"}
                if stop_status == 400:
                    command["extra"] = True
                pending = queue("/api/control", command)
            with patch.object(book, "snapshot", wraps=book.snapshot) as snapshot:
                handle()
                response = report.getresponse()
                assert response.status == 503
                assert json.loads(response.read()) == {"error": "BACKTEST_ENGINE_UNAVAILABLE", "reason": "RUNNING"}
                yield
                # Include the loop's deadline check before the next dispatch.
                snapshot.assert_not_called()
            # The next dispatch crosses t=2. A cold import in the previous
            # dispatch would already have triggered the opening BUY.
            now = 2.1
            if stop_status is not None:
                dispatch_stop(pending, command)
            yield
            assert loads == []
            if stop_status == 503:
                assert server.timeout is None
                stopped, head = read_stop_evidence(observer)
                assert head == broken_head
                assert stopped["logs"][-1]["code"] == "STOP"
                assert stopped == dict(running, status="STOPPED", stop_reason="STOP",
                                       logs=running["logs"] + [stopped["logs"][-1]])
                raise Finished
            state = server.engine.state()
            if stop_status == 200:
                assert state["status"] == "STOPPED" and state["first_frame"] is None
                assert state["orders"] == state["fills"] == state["quotes"] == []
                assert state["accounts"] == before["accounts"]
            else:
                assert state["status"] == "RUNNING" and state["stop_reason"] is None
                assert state["first_frame"]["action"] == "BUY"
                assert len(state["orders"]) == len(state["fills"]) == 1
            raise Finished

        script = clients.enter_context(closing(requests()))
        monkeypatch.setattr(server, "handle_request", lambda: next(script))
        with pytest.raises(Finished):
            cli.main()


def test_http_offline_backtest_retry_after_pause(tmp_path):
    from test_demo import desk

    config = backtest_config()
    with desk(tmp_path) as (demo, request):
        command = dict(action="start", config=demo.state()["config"])
        code, running = request("POST", "/api/control", command)
        assert code == 200 and running["status"] == "RUNNING"
        with backtest_reads_only(demo, refused=True) as statements:
            assert request("POST", "/api/backtest", {}) == (400, {"error": "INVALID_BACKTEST"})
            assert statements == []
            assert request("POST", "/api/backtest", config) == (
                503, {"error": "BACKTEST_ENGINE_UNAVAILABLE", "reason": "RUNNING"})
            assert statements == ["SELECT body,seal FROM demo WHERE id=1"]
        assert demo.state() == running
        code, paused = request("POST", "/api/control", {"action": "pause"})
        assert code == 200 and paused["status"] == "PAUSED"
        with backtest_reads_only(demo, refused=False) as statements:
            code, report = request("POST", "/api/backtest", config)
            assert statements == ["SELECT body,seal FROM demo WHERE id=1"]
        assert code == 200 and [row["net_minor"] for row in report["metrics"]] == [1760, 7800]
        assert demo.state() == paused


@pytest.mark.parametrize("fault", ["seal", "missing", "unknown", "read-error"])
def test_http_offline_backtest_untrusted_status(tmp_path, fault):
    from test_demo import desk

    with desk(tmp_path) as (demo, request):
        demo.control(dict(action="start", config=demo.state()["config"]))
        demo.tick()
        paused = demo.control({"action": "pause"})
        assert paused["status"] == "PAUSED" and len(paused["fills"]) == 1
        # Even a plausible PAUSED value needs an intact seal. Conversely,
        # a valid seal alone does not establish a recognized status.
        if fault == "seal":
            demo.db.execute("UPDATE demo SET seal='broken' WHERE id=1")
        elif fault != "read-error":
            state = demo._load()
            if fault == "missing":
                del state["status"]
            else:
                state["status"] = "UNKNOWN"
            demo.db.execute("UPDATE demo SET body=?, seal=? WHERE id=1",
                            (json.dumps(state).encode(), digest(state)))
        with backtest_reads_only(demo, refused=True) as statements, patch.object(
                demo, "_load", wraps=demo._load) as load:
            if fault == "read-error":
                load.side_effect = sqlite3.OperationalError("unreadable")
            bad = backtest_config()
            bad["HK-S"]["qty"] = 101
            assert request("POST", "/api/backtest", bad) == (400, {"error": "INVALID_BACKTEST"})
            load.assert_not_called()
            assert statements == []
            assert request("POST", "/api/backtest", backtest_config()) == (
                503, {"error": "BACKTEST_ENGINE_UNAVAILABLE", "reason": "STATUS_UNAVAILABLE"})
            load.assert_called_once_with()
            assert statements == ([] if fault == "read-error" else ["SELECT body,seal FROM demo WHERE id=1"])


def test_http_offline_backtest_engine_missing(tmp_path):
    from importlib.metadata import PackageNotFoundError

    from backend.backtest import event_engine
    from test_demo import desk

    config = backtest_config()
    with desk(tmp_path) as (demo, request):
        before = demo.state()
        assert request("POST", "/api/backtest", config)[0] == 200
        with patch.object(event_engine, "version", side_effect=PackageNotFoundError("bt")) as version:
            assert request("POST", "/api/backtest", config) == (
                503, {"error": "BACKTEST_ENGINE_UNAVAILABLE", "reason": "DEPENDENCY_UNAVAILABLE"})
            assert request("POST", "/api/backtest", {}) == (400, {"error": "INVALID_BACKTEST"})
            version.assert_called_once_with("bt")
        assert request("GET", "/api/state") == (200, before)


@pytest.mark.parametrize("stage", ["DataFrame", "Strategy", "Backtest"])
@pytest.mark.parametrize("error", [ImportError, ValueError])
def test_http_offline_backtest_second_market_construction(tmp_path, monkeypatch, stage, error):
    from unittest.mock import Mock

    from backend.backtest import event_engine, micro
    from test_demo import desk

    bt, pd, bt_version = event_engine._dependencies()
    # Patch only the adapter's second pair of factories, never pandas within bt.
    second_bt, second_pd = Mock(wraps=bt), Mock(wraps=pd)
    factory = getattr(second_pd if stage == "DataFrame" else second_bt, stage)
    factory.side_effect = error("RUNNING /private/second-market")
    load = Mock(side_effect=[(bt, pd, bt_version), (second_bt, second_pd, bt_version)])
    monkeypatch.setattr(event_engine, "_dependencies", load)
    monkeypatch.setattr(micro, "replay", lambda *a, **kw: pytest.fail("legacy fallback"))
    config = backtest_config()
    with desk(tmp_path) as (demo, request):
        before = demo.state()
        expected = {"error": "BACKTEST_ENGINE_UNAVAILABLE"}
        if error is ImportError:
            expected["reason"] = "DEPENDENCY_UNAVAILABLE"
        assert request("POST", "/api/backtest", config) == (503, expected)
        factory.assert_called_once()
        config["HK-S"]["qty"] = 101
        assert request("POST", "/api/backtest", config) == (400, {"error": "INVALID_BACKTEST"})
        assert load.call_count == 2
        assert demo.state() == before


@pytest.mark.parametrize("fault", ["commission", "unclassified"])
def test_http_offline_backtest_second_book(tmp_path, monkeypatch, fault):
    from backend.backtest import event_engine
    from test_demo import desk

    bt, _, _ = event_engine._dependencies()
    original = bt.Backtest.run
    markets = []

    def disrupt(trial):
        markets.extend(trial.data.columns)
        if "HK-S" in trial.data.columns:
            if fault == "unclassified":
                # The same message alone must not earn a public reason.
                raise event_engine.BacktestUnavailable("BACKTEST_RECONCILIATION_FAILED")
            trial.strategy.set_commissions(lambda q, p: 101)
        original(trial)

    monkeypatch.setattr(bt.Backtest, "run", disrupt)
    expected = {"error": "BACKTEST_ENGINE_UNAVAILABLE"}
    if fault == "commission":
        expected["reason"] = "RECONCILIATION_FAILED"
    with desk(tmp_path) as (demo, request):
        before = demo.state()
        assert request("POST", "/api/backtest", backtest_config()) == (503, expected)
        assert markets == ["US-S", "HK-S"]
        assert demo.state() == before


def test_http_offline_backtest_isolated(tmp_path):
    def us_points(bar, quote):
        return [dict(at="2026-03-06T14:33:00.002Z", equity_minor=bar),
                dict(at="2026-03-06T14:33:01.002Z", equity_minor=quote)]

    def hk_points(bar, quote):
        return [dict(at="2026-01-05T05:01:00.002Z", equity_minor=bar),
                dict(at="2026-01-05T05:01:01.002Z", equity_minor=quote)]

    path = tmp_path / "separate.sqlite3"
    endpoint = "/api/backtest"
    config = backtest_config()
    with service(path, "new"), closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as observer:
        before = exchange()
        assert before["status"] == "PAUSED"
        version = observer.execute("PRAGMA data_version").fetchone()
        result = exchange(config, path=endpoint)
        us_trades = [
            dict(side="BUY", qty=10, at="2026-03-06T14:32:01.002Z", price_minor=10102, fee_minor=100),
            dict(side="SELL", qty=10, at="2026-03-06T14:33:01.002Z", price_minor=10298, fee_minor=100),
        ]
        hk_trades = [
            dict(side="BUY", qty=100, at="2026-01-05T05:00:01.002Z", price_minor=1010, fee_minor=100),
            dict(side="SELL", qty=100, at="2026-01-05T05:01:01.002Z", price_minor=1090, fee_minor=100),
        ]
        assert result == dict(mode="BACKTEST", engine=dict(name="bt", version="1.4.1"), config=config, metrics=[
            dict(strategy="trend-2-v1", route="US-S", currency="USD", buy_outcome="FILLED", net_minor=1760, return_bps=18,
                 initial_minor=1000000, trades=us_trades, drawdown_points=us_points(997880, 1001760),
                 fees_minor=200, max_drawdown_bps=21, closed_trades=1, win_rate_bps=10000),
            dict(strategy="trend-2-v1", route="HK-S", currency="HKD", buy_outcome="FILLED", net_minor=7800, return_bps=78,
                 initial_minor=1000000, trades=hk_trades, drawdown_points=hk_points(998400, 1007800),
                 fees_minor=200, max_drawdown_bps=16, closed_trades=1, win_rate_bps=10000),
        ])
        # A losing round trip has a real zero win rate. No round trip has no rate.
        mixed = {"US-S": {"qty": 1, "min_move_bps": 0}, "HK-S": {"qty": 100, "min_move_bps": 102}}
        report = exchange(mixed, path=endpoint)
        assert report["mode"] == "BACKTEST" and report["config"] == mixed
        us, hk = report["metrics"]
        # At U4 the one-share loss is 10102 + 100 - 9900 = 302 cents, or 3.02 bp.
        assert us == dict(strategy="trend-2-v1", route="US-S", currency="USD", buy_outcome="FILLED", net_minor=-4,
                          initial_minor=1000000, trades=[dict(t, qty=1) for t in us_trades],
                          drawdown_points=us_points(999698, 999996),
                          return_bps=0, fees_minor=200, max_drawdown_bps=3, closed_trades=1, win_rate_bps=0)
        assert all(type(us[key]) is int for key in (
            "net_minor", "return_bps", "fees_minor", "max_drawdown_bps", "closed_trades", "win_rate_bps"))
        assert (hk["currency"], hk["closed_trades"], hk["win_rate_bps"]) == ("HKD", 0, None)
        assert hk["buy_outcome"] == "NOT_TRIGGERED"
        assert hk["initial_minor"] == 1000000 and hk["trades"] == []
        assert hk["drawdown_points"] == hk_points(1000000, 1000000)
        assert all(hk[key] == 0 for key in ("fees_minor", "net_minor", "return_bps", "max_drawdown_bps"))
        rejected = {"US-S": {"qty": 100, "min_move_bps": 0}, "HK-S": {"qty": 1100, "min_move_bps": 0}}
        no_fills = exchange(rejected, path=endpoint)
        assert no_fills["engine"] == {"name": "bt", "version": "1.4.1"}
        rows = no_fills["metrics"]
        assert [(r["route"], r["buy_outcome"]) for r in rows] == [("US-S", "CASH"), ("HK-S", "DEPTH")]
        assert [r["drawdown_points"] for r in rows] == [us_points(1000000, 1000000), hk_points(1000000, 1000000)]
        for row in rows:
            assert row["initial_minor"] == 1000000 and row["trades"] == []
            assert row["closed_trades"] == 0 and row["win_rate_bps"] is None
            assert row["net_minor"] == row["fees_minor"] == row["return_bps"] == row["max_drawdown_bps"] == 0
        assert exchange({"action": "start"}, path=endpoint, expected=400) == {"error": "INVALID_BACKTEST"}
        assert exchange(config, expected=400) == {"error": "CONTROL_DENIED"}
        assert exchange() == before
        assert observer.execute("PRAGMA data_version").fetchone() == version
