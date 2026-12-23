"""T4 must recheck committed T2 facts and local release order after reconnect."""

import json

import pytest
from psycopg.types.json import Jsonb

from backend.core.markets.booking import Booking
from backend.core.markets.samples import encode
from backend.data.outbox import digest
from backend.oms import store
from backend.simulator.markets.evidence import STOCKS
from tests.core_markets.test_booking import delivery, lab, matched, settle, snapshot, start


def assert_frozen(t, b, reason):
    before = b.observe(t.db)
    n = before["applied"] + 1
    with t.connect() as db:
        worker = Booking(b.access, t.account, t.connect)
        code = worker.recover(db)
        after = worker.observe(db)
    print("RECOVERY", reason, code, after["balances"], after["released"], after["writes"])
    assert code == reason == after["frozen"] == after["audit"][n]["code"]
    assert (after["received"], after["applied"]) == (n + 1, n)
    assert after["audit"].keys() == before["audit"].keys() | {n}
    assert all(after["audit"][i] == a for i, a in before["audit"].items())
    assert after["audit"][n]["before"] == after["audit"][n]["after"] == before["balances"]
    for key in ("inbox", "balances", "positions", "fills", "released"):
        assert before[key] == after[key]
    counts = before["writes"]
    assert after["writes"] == dict(counts, audit=counts["audit"] + 1, control=counts["control"] + 1)
    with t.connect() as db:
        again = Booking(b.access, t.account, t.connect)
        assert again.recover(db) == "FROZEN"
        assert again.observe(db) == after


def inject(t, route, fault):
    """Keep the test schema's regular OMS audit and commit boundary intact."""
    with t.connect() as writer, store.locked(writer, "SYNTHETIC_CONFLICT") as tx:
        attempt = route + ":attempt"
        consumption = route + ":consumption"
        prior = tx.get(attempt)
        extra = dict(prior["value"], attempt_id="unmatched")
        if fault == "consumption":
            tx.add(consumption, dict(tx.get(consumption), consumed_by="unmatched"), "extra")
        elif fault == "attempt":
            tx.add(attempt, dict(prior, value=extra, hash=digest(extra)), "extra")
        elif fault == "duplicate_pair":
            for kind in (consumption, attempt):
                tx.add(kind, tx.get(kind), "copy")
        elif fault == "foreign":
            tx.add("OTHER:consumption", tx.get(consumption))
        elif fault in ("missing_attempt", "missing_consumption"):
            kind = route + ":" + fault.removeprefix("missing_")
            del tx.facts[kind]
            writer.execute("DELETE FROM oms_fact WHERE kind=%s", (kind,))
        else:
            other, = set(STOCKS) - {route}
            row = tx.get(consumption)
            if fault == "wrong_authorization":
                row["authorization_id"] = tx.get(other + ":consumption")["authorization_id"]
            elif fault == "wrong_attempt":
                row["consumed_by"] = tx.get(other + ":consumption")["consumed_by"]
            elif fault == "reused_attempt":
                row["consumed_by"] = tx.get(other + ":consumption")["consumed_by"]
                prior["value"]["attempt_id"] = row["consumed_by"]
                prior["hash"] = digest(prior["value"])
                writer.execute("UPDATE oms_fact SET body=%s WHERE kind=%s", (Jsonb(prior), attempt))
            else:
                pytest.fail(fault)
            writer.execute("UPDATE oms_fact SET body=%s WHERE kind=%s", (Jsonb(row), consumption))


@pytest.mark.parametrize("route", STOCKS)
@pytest.mark.parametrize("mode,fault", [("FULL", "consumption"), ("LOST", "consumption"),
                                        ("LOST", "attempt")])
def test_extra_t2_fact_after_receipt(lab, route, mode, fault):
    t = lab(mode)
    b = start(t)
    item = matched(t, route)
    assert b.receive(t.db, **item) == 1
    inject(t, route, fault)
    assert b.receive(t.db, **item) == 2
    assert_frozen(t, b, "CONSUMPTION_MISMATCH")
    assert t.source.counts()[t.join[route]["intent"]]["submissions"] == 1


@pytest.mark.parametrize("fault", ["missing_attempt", "missing_consumption", "wrong_attempt",
                                   "wrong_authorization", "duplicate_pair", "reused_attempt", "foreign"])
def test_other_order_cannot_hide_a_t2_conflict(lab, fault):
    t = lab()
    b = start(t)
    item = matched(t, "US-S")
    inject(t, "HK-S", fault)
    for _ in range(2):
        b.receive(t.db, **item)
    assert_frozen(t, b, "CONSUMPTION_MISMATCH")


def cancelled(t):
    b = start(t)
    for route in STOCKS:
        settle(t, b, matched(t, route), "BOOKED")
    for route in ("HK-S", "US-S"):
        raw = t.source.confirm_cancel(t.join[route]["intent"])
        assert t.restart(route) == "CANCELLED"
        settle(t, b, delivery(t, route, raw, "cancel"), "STATUS")
    for route in ("HK-S", "US-S"):
        assert t.account.release(t.db, route) == "RELEASED"
        assert t.restart(route) == "CANCELLED"
    assert b.observe(t.db)["balances"]["reserved"] == {"USD": 6000, "HKD": 200000}
    return b


def test_reverse_core_release_on_reconnect(lab):
    t = lab("CANCEL")
    b = cancelled(t)
    assert b.receive(t.db, **snapshot(t, "US-S")) == 5
    assert b.receive(t.db, **snapshot(t, "HK-S")) == 6
    assert_frozen(t, b, "RELEASE_ORDER")


def test_correct_release_prefix_survives_reconnect(lab):
    t = lab("CANCEL")
    b = cancelled(t)
    for route in ("HK-S", "US-S"):
        for _ in range(2):
            b.receive(t.db, **snapshot(t, route))
    for code in ("RELEASE", "SNAPSHOT_REPLAY", "RELEASE", "SNAPSHOT_REPLAY"):
        with t.connect() as db:
            assert Booking(b.access, t.account, t.connect).recover(db) == code
    v = b.observe(t.db)
    assert v["writes"]["release"] == v["writes"]["release_call"] == 2
    assert v["released"] == {"HK-S": 200000, "US-S": 6000}
    assert v["balances"]["reserved"] == {"USD": 0, "HKD": 0}


def test_extra_consumer_also_blocks_release(lab):
    t = lab("CANCEL")
    b = cancelled(t)
    b.receive(t.db, **snapshot(t, "HK-S"))
    inject(t, "US-S", "consumption")
    b.receive(t.db, **snapshot(t, "US-S"))
    assert_frozen(t, b, "CONSUMPTION_MISMATCH")


@pytest.mark.parametrize("route,ccy", [("HK-S", "HKD"), ("US-S", "USD")])
def test_local_cash_off_one(lab, route, ccy):
    t = lab("CANCEL")
    b = cancelled(t)
    if route == "US-S":
        settle(t, b, snapshot(t, "HK-S"), "RELEASE")
        assert b.observe(t.db)["released"] == {"HK-S": 200000}
    item = snapshot(t, route)
    bad = json.loads(item["raw"])
    bad["cash"][ccy] += 1
    b.receive(t.db, **dict(item, raw=encode(bad)))
    b.receive(t.db, **item)
    assert_frozen(t, b, "CASH_MISMATCH")


@pytest.mark.parametrize("fault", ["missing_cash", "missing_peer", "boolean", "mixed"])
def test_invalid_cash_shape_or_other_difference(lab, fault):
    t = lab("CANCEL")
    b = cancelled(t)
    item = snapshot(t, "HK-S")
    bad = json.loads(item["raw"])
    bad["cash"]["HKD"] += 1
    if fault == "missing_cash":
        del bad["cash"]
    elif fault == "missing_peer":
        del bad["cash"]["USD"]
    elif fault == "boolean":
        bad["cash"]["HKD"] = True
    else:
        bad["shares"]["HK-S"] += 100
    b.receive(t.db, **dict(item, raw=encode(bad)))
    b.receive(t.db, **item)
    assert_frozen(t, b, "ACCOUNT_MISMATCH")
