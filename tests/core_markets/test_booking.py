"""Run the original upstream pair. No fixture grants, order IDs or risk decisions."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from uuid import uuid4

import pytest

from backend.core.markets.booking import Booking
from backend.core.markets.samples import encode
from backend.simulator.markets.evidence import STOCKS
from tests.core_markets.conftest import ACCESS
from tests.oms.conftest import connect
from tests.oms.test_handoff import PLANS, Lab
from tests.oms.test_stock import Disconnect


@pytest.fixture
def lab():
    """Return space to the shared disposable tmpfs after each isolated experiment."""
    if os.getenv("DATA01_OPS_TEST") != "1":
        pytest.skip("Requires isolated Ops PostgreSQL")
    schema = "booking_" + uuid4().hex
    with connect(schema) as db:
        assert db.info.host == "/run/data01"
        db.execute(f"CREATE SCHEMA {schema}")
        try:
            yield lambda mode="FULL": Lab(db, schema, mode)
        finally:
            db.execute(f"DROP SCHEMA {schema} CASCADE")


def start(t):
    for route in STOCKS:
        t.ready(route)
    b = Booking(replace(ACCESS, verified_snapshot=True), t.account, t.connect)
    b.initialize(t.db)
    initial = b.observe(t.db)
    assert initial["balances"]["reserved"] == {"USD": 10000, "HKD": 400000}
    for route in STOCKS:
        result = "UNKNOWN" if t.mode == "LOST" else "ACCEPTED"
        assert t.race(route, t.lease[route], t.lease[route]) == sorted(["NOT_READY", result])
        t.once(route)
    assert b.observe(t.db) == initial
    return b


def delivery(t, route, raw, alias="original"):
    e = t.source.evidence(t.join[route]["intent"])
    return dict(route=route, raw=raw, acceptance=encode(asdict(e["accepted"])),
                event_id=route+"-event-"+alias, report_id=route+"-report-"+alias)


def matched(t, route):
    ref = t.join[route]["intent"]
    if t.mode == "CANCEL":
        t.source.cancel(ref)
    raw = t.match(route)
    if t.mode == "LOST":
        assert t.restart(route) == "UNKNOWN"
        t.source.reconnect(ref)
        assert t.source.replay(ref, (2, 1, 2)) == (raw, t.source.replay(ref, (1,))[0], raw)
    f = t.source.evidence(ref)["fills"][t.join[route]["execution_id"]]
    for k in ("A", "A", "B"):
        assert t.open(route).notify(dict(event_id=route+k, report_id=route+k, fill=f)) == "QUEUED"
    assert t.restart(route) == ("FILLED" if t.mode == "FULL" else "OPEN")
    return delivery(t, route, raw)


def settle(t, b, item, code):
    n = b.receive(t.db, **item)
    with t.connect() as db:
        assert b.observe(db)["applied"] == n - 1
        assert b.recover(db) == code
        view = b.observe(db)
        assert view["applied"] == n
        print("T4", n, code, view["balances"], view["writes"])
        if code in ("BOOKED", "RELEASE", "EXECUTION_CONFLICT"):
            print("RECEIPT", json.dumps(view["audit"][n], sort_keys=True))
            print("ORIGINAL", json.dumps({k: v.decode() if type(v) is bytes else v
                                           for k, v in item.items()}, sort_keys=True))
        return view


def snapshot(t, route):
    return dict(route=route, source="ACCOUNT", raw=encode(t.source.account()),
                event_id="snapshot", report_id="snapshot")


@pytest.mark.parametrize("mode", ["FULL", "LOST", "CANCEL"])
def test_originals(lab, mode):
    t = lab(mode)
    b = start(t)
    for route in STOCKS:
        item = matched(t, route)
        first = settle(t, b, item, "BOOKED")
        if mode == "LOST":
            ack, = t.source.replay(t.join[route]["intent"], (1,))
            assert settle(t, b, delivery(t, route, ack, "ack"), "STATUS")["balances"] == first["balances"]
        for copy in (item, delivery(t, route, item["raw"], "alias")):
            assert settle(t, b, copy, "DUPLICATE")["balances"] == first["balances"]
        assert t.source.counts()[t.join[route]["intent"]]["submissions"] == 1
    full = mode == "FULL"
    check = b.observe(t.db)
    assert check["balances"]["cash"] == ({"USD": 90000, "HKD": 600000} if full else
                                          {"USD": 96004, "HKD": 800500})
    assert check["balances"]["shares"] == ({"US-S": 10, "HK-S": 200} if full else
                                            {"US-S": 4, "HK-S": 100})
    held = {"USD": 6000, "HKD": 200000}
    assert check["balances"]["reserved"] == (dict(USD=0, HKD=0) if full else held)
    assert check["writes"]["entry"] == len(check["fills"]) == 2
    assert check["balances"]["total_value"] is check["balances"]["fx_as_of"] is None
    assert t.db.execute("SELECT count(*) FROM booking_entry e JOIN booking_audit a USING(n) "
                        "WHERE e.xmin=a.xmin AND e.credit=e.debit").fetchone() == (2,)
    if not full:
        assert 96020 - check["balances"]["cash"]["USD"] == 16
    if mode != "CANCEL":
        settle(t, b, snapshot(t, "US-S"), "MATCH")
    else:
        for route in reversed(STOCKS):
            raw = t.source.confirm_cancel(t.join[route]["intent"])
            assert t.restart(route) == "CANCELLED"
            status = settle(t, b, delivery(t, route, raw, "status"), "STATUS")
            assert status["balances"]["reserved"] == held
            if route == "HK-S":
                assert t.account.release(t.db, route) == "RETAINED"
        for route, currency in (("HK-S", "HKD"), ("US-S", "USD")):
            assert t.account.release(t.db, route) == "RELEASED"
            assert t.restart(route) == "CANCELLED"
            cut = snapshot(t, route)
            view = settle(t, b, cut, "RELEASE")
            assert view["released"][route] == held[currency]
            held[currency] = 0
            assert view["balances"]["reserved"] == held
            assert settle(t, b, cut, "SNAPSHOT_REPLAY")["balances"] == view["balances"]
        assert view["writes"]["release"] == 2
    assert b.recover(t.db) == "IDLE"


@pytest.mark.parametrize("route", STOCKS)
@pytest.mark.parametrize("fault,code", [
    ("missing", "MISSING_ACCEPTANCE"), ("ack", "ACCEPTANCE_MISMATCH"),
    ("wrong", "ACCEPTANCE_MISMATCH"), ("early", "MISSING_CONFIRMATION"),
    ("raw", "ORIGINAL_MISMATCH"), ("source", "SOURCE_UNTRUSTED"),
    ("consumption", "HISTORY_DAMAGED"), ("confirmation", "HISTORY_DAMAGED"),
    ("stale", "STALE_CUT"), ("issuer", "ISSUANCE_MISSING"),
    ("marker", "MARKER_MISMATCH"), ("review", "HANDOFF_MISMATCH"),
])
def test_closed(lab, route, fault, code, monkeypatch):
    t = lab()
    b = start(t)
    ref = t.join[route]["intent"]
    item = delivery(t, route, t.match(route)) if fault == "early" else matched(t, route)
    if fault == "missing":
        item["acceptance"] = None
    elif fault == "ack":
        item["acceptance"] = t.source.replay(ref, (1,))[0]
    elif fault == "wrong":
        item["acceptance"] = encode(dict(json.loads(item["acceptance"]), position=1))
    elif fault == "raw":
        item["raw"] += b" "
    elif fault == "source":
        item["source"] = "SIM-02"
    elif fault in ("consumption", "confirmation"):
        t.db.execute("DELETE FROM oms_fact WHERE kind=%s", (route+":"+fault,))
    elif fault == "stale":
        t.source.query(ref, 999)
    elif fault == "issuer":
        monkeypatch.delitem(t.account.issuer._issued, ref)
    elif fault in ("marker", "review"):
        original = t.source.evidence(ref)
        if fault == "marker":
            original["records"][1]["identity"] = "wrong"
        else:
            original["proof"].consumption["consumed_by"] = "wrong"
        monkeypatch.setattr(t.source, "evidence", lambda key: original)
    before = b.observe(t.db)
    view = settle(t, b, item, code)
    assert view["balances"] == before["balances"] and view["frozen"] == code
    assert b.recover(t.db) == "FROZEN"
    assert view["writes"]["entry"] == 0


@pytest.mark.parametrize("first", STOCKS)
def test_x1_divergent_histories(lab, first):
    """Fault injection only. Fork the upstream at the pre-match checkpoint.

    A healthy source forbids a second X1. Simulate upstream loss of that suffix,
    keeping both original tickets and all Core evidence, including the first
    committed X1. Each branch must actually match and commit its own H7.
    """
    t = lab()
    b = start(t)
    second, = set(STOCKS) - {first}
    tables = ("oms_control", "oms_fact", "oms_audit")
    for table in tables:
        t.db.execute(f"CREATE TEMP TABLE saved_{table} AS TABLE {table}")
    ref = t.join[first]["intent"]
    checkpoint = t.source._journals[ref].stage()

    def match(route):
        x = json.loads((PLANS / "x1" / f"{route}.fill.json").read_bytes())
        key = t.join[route]["intent"]
        raw = t.source.match(key, x["execution_id"], x["qty_delta"], x["price_minor"])
        assert json.loads(raw)["sequence"] == x["sequence"]
        assert t.restart(route) == "OPEN"
        return delivery(t, route, raw)

    item = match(first)
    before = settle(t, b, item, "BOOKED")
    settle(t, b, item, "DUPLICATE")
    settle(t, b, delivery(t, first, item["raw"], "alias"), "DUPLICATE")
    with pytest.raises(ValueError, match="EXECUTION_CONFLICT"):
        match(second)
    with t.source.lock, t.db.transaction():
        for table in tables:
            t.db.execute(f"DELETE FROM {table}")
            t.db.execute(f"INSERT INTO {table} TABLE saved_{table}")
        t.source._journals[ref] = checkpoint
    view = settle(t, b, match(second), "EXECUTION_CONFLICT")
    assert view["frozen"] == "EXECUTION_CONFLICT" and b.recover(t.db) == "FROZEN"
    assert view["fills"] == before["fills"] and view["balances"] == before["balances"]
    assert view["writes"]["entry"] == 1 and list(view["fills"]) == ["X1"]


@pytest.mark.parametrize("phase", ["inbox", "entry", "cursor", "receipt_lost", "commit_lost"])
def test_restart(lab, phase):
    t = lab()
    b = start(t)
    item = matched(t, "US-S")
    row = b.receive(Disconnect(t.db, 1) if phase == "receipt_lost" else t.db, **item)
    if phase == "receipt_lost":
        assert row["code"] == "COMMIT_UNKNOWN" and row["observed"]["received"] == 1
    else:
        assert row == 1
    if phase in ("entry", "cursor"):
        text = "INSERT INTO booking_entry" if phase == "entry" else "UPDATE booking_control SET applied"

        class Stop(Disconnect):
            def execute(self, sql, *args):
                result = self.db.execute(sql, *args)
                if sql.startswith(text):
                    raise RuntimeError("interrupt")
                return result

        with pytest.raises(RuntimeError, match="interrupt"):
            b.recover(Stop(t.db, 5))
        view = b.observe(t.db)
        assert view["writes"]["entry"] == 1 and not view["audit"] and not view["fills"]
        assert view["balances"]["cash"]["USD"] == 100000
    if phase == "commit_lost":
        res = b.recover(Disconnect(t.db, 1))
        assert res["code"] == "COMMIT_UNKNOWN" and res["observed"]["applied"] == 1
    with t.connect() as db:
        restarted = Booking(b.access, t.account, t.connect)
        assert restarted.recover(db) == ("IDLE" if phase == "commit_lost" else "BOOKED")
        assert restarted.recover(db) == "IDLE"
        assert restarted.observe(db)["balances"]["cash"]["USD"] == 90000
        assert db.execute("SELECT count(DISTINCT xmin::text) FROM ("
                          "SELECT xmin FROM booking_control UNION ALL SELECT xmin FROM booking_audit "
                          "UNION ALL SELECT xmin FROM booking_entry UNION ALL SELECT xmin FROM "
                          "booking_position WHERE route='US-S' UNION ALL SELECT xmin FROM "
                          "booking_funds WHERE currency='USD') AS tx").fetchone() == (1,)


def test_parallel_recovery(lab):
    t = lab()
    b = start(t)
    item = matched(t, "HK-S")
    assert [b.receive(t.db, **item) for _ in range(2)] == [1, 2]

    def recover(_):
        with t.connect() as reader:
            return b.recover(reader)

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(recover, range(2))) == ["BOOKED", "DUPLICATE"]
    assert b.observe(t.db)["writes"]["post"] == 1


@pytest.mark.parametrize("fault", ["cash", "shares", "reserved", "executions", "orders", "premature"])
def test_release_cut_required(lab, fault):
    t = lab("CANCEL")
    b = start(t)
    for route in STOCKS:
        settle(t, b, matched(t, route), "BOOKED")
        t.source.confirm_cancel(t.join[route]["intent"])
        assert t.restart(route) == "CANCELLED"
    item = snapshot(t, "HK-S")
    if fault != "premature":
        assert t.account.release(t.db, "HK-S") == "RELEASED"
        item["raw"] = encode(dict(json.loads(item["raw"]), **{fault: {}}))
    v = settle(t, b, item, "RELEASE_MISSING" if fault == "premature" else "ACCOUNT_MISMATCH")
    assert v["balances"]["reserved"] == {"HKD": 200000, "USD": 6000}
    assert not v["released"]


@pytest.mark.parametrize("change", [dict(scope=("SIMULATOR", "B")), dict(live_enabled=True),
                                    dict(allow_options=True), dict(permitted=False)])
def test_unauthorized(lab, change):
    t = lab()
    b = start(t)
    before = b.observe(t.db)
    denied = Booking(replace(b.access, **change), t.account, t.connect)
    for operation in (denied.observe, denied.recover):
        with pytest.raises(ValueError, match="FORBIDDEN"):
            operation(t.db)
    with pytest.raises(ValueError, match="FORBIDDEN"):
        denied.receive(t.db, route="US-S", event_id="e", report_id="r", raw=b"")
    with t.db.transaction(), pytest.raises(RuntimeError, match="OUTER_TRANSACTION"):
        b.recover(t.db)
    assert before == b.observe(t.db)


@pytest.mark.parametrize("table", ["inbox", "entry", "audit", "funds", "position"])
def test_corrupt_prefix(lab, table):
    t = lab()
    b = start(t)
    settle(t, b, matched(t, "US-S"), "BOOKED")
    t.db.execute(f"TRUNCATE booking_{table} CASCADE")
    assert b.recover(t.db) == "HISTORY_INVALID"
    with pytest.raises((ValueError, KeyError)):
        b.observe(t.db)


def test_cannot_clear_freeze_and_consume_pending(lab):
    t = lab()
    b = start(t)
    item = matched(t, "US-S")
    settle(t, b, dict(item, acceptance=None), "MISSING_ACCEPTANCE")
    assert b.receive(t.db, **item) == 2
    assert b.recover(t.db) == "FROZEN"
    t.db.execute("UPDATE booking_control SET frozen=NULL")
    assert b.recover(t.db) == "HISTORY_INVALID"
    assert t.db.execute("SELECT count(*) FROM booking_entry").fetchone() == (0,)


@pytest.mark.parametrize("key,reason", [("event_id", "EVENT_CONFLICT"), ("report_id", "REPORT_CONFLICT")])
def test_alias_cannot_cross_orders(lab, key, reason):
    t = lab()
    b = start(t)
    first = matched(t, "US-S")
    other = matched(t, "HK-S")
    before = settle(t, b, first, "BOOKED")
    after = settle(t, b, dict(other, **{key: first[key]}), reason)
    assert after["frozen"] == reason and before["balances"] == after["balances"]


def test_replaced_source_no_lookup(lab, monkeypatch):
    t = lab()
    b = start(t)
    item = matched(t, "US-S")
    monkeypatch.setattr(t.account, "source", object())
    assert settle(t, b, item, "SOURCE_CHANGED")["writes"]["post"] == 0
