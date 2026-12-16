"""Fixed synthetic plan. Proofs come from the harness, never the submit call."""

import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path

import pytest

from backend.simulator.markets.evidence import Config, Grant, Order, Review
from backend.simulator.markets.gateway import Gateway

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = json.loads((ROOT / "contracts/market-v2/examples.json").read_bytes())
DATA = json.loads((ROOT / "tests/data/market_quotes.json").read_bytes())
STOCKS = ("US-S", "HK-S")
OPTIONS = ("US-C", "US-P", "HK-C", "HK-P")
CASES = {"US-S": "D2-US-S-dst", "HK-S": "D2-HK-S-reopen"}
FILL = {"US-S": (4, 999, 3996), "HK-S": (100, 1995, 199500)}
REF = "original-1"  # Intentionally identical in independent route experiments.


def offset(at, ms):
    t = datetime.fromisoformat(at) + timedelta(milliseconds=ms)
    return t.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def wire(obj):
    return json.dumps(obj, sort_keys=True).encode()


def quote(route, case=None):
    snapshot = deepcopy(EXAMPLES[route])
    if case:
        snapshot["as_of"] = case["as_of"]
    return dict(snapshot=snapshot, snapshot_id=case["id"] if case else CASES.get(route, route),
                received_at=snapshot["as_of"], available_at=snapshot["as_of"],
                license="SYNTHETIC_ONLY", adjustment_version="raw-v1", delayed=False,
                **DATA["books"][route])


def inputs(route, raw=None, at=None):
    doc = quote(route)
    source = doc["snapshot"]
    at = at or source["as_of"]
    order = Order(REF, route, raw if raw is not None else wire(doc),
                  source["qty"], source["lots"], source["price_minor"])
    grant = Grant("synthetic-risk", order.digest(), "auth-1", "attempt-1", "hold-1", "relay",
                  3, 7, at, offset(at, 6000), offset(at, 7000))
    review = Review(at, grant.digest(), 3, 7, True, True, True, True, True, False, False, False)
    config = Config("SIMULATOR", "A", False, False, route)

    def resolve(session):
        if session == "foreign":
            return "SIMULATOR", "B", route, "relay", frozenset(["read", "submit"])
        if session == "wrong-market":
            return "SIMULATOR", "A", other(route), "relay", frozenset(["read", "submit"])
        if session not in ("relay", "control", "reader", "other"):
            return None
        actions = {"control": ["control"], "reader": ["read"]}.get(session, ["read", "submit", "cancel"])
        return "SIMULATOR", "A", route, session, frozenset(actions)

    return config, order, grant, review, resolve


def other(route):
    return "HK-S" if route == "US-S" else "US-S"


def record(case, route, at, expected, actual, **details):
    binding = EXAMPLES[route]["binding"]
    print("SIM02", case, route, binding["calendar_id"], binding["calendar_version"], at,
          expected, actual, json.dumps(details, sort_keys=True))
    assert actual == expected


@pytest.fixture(params=STOCKS)
def plan(request):
    return inputs(request.param)


def test_lost_ack_has_same_source_bytes_as_normal(plan):
    _, order, grant, review, _ = plan
    qty, price, gross = FILL[order.route]
    normal = Gateway(*plan)
    lost = Gateway(*plan, fault="LOSE_ACK")
    for gateway in (normal, lost):
        assert gateway.query("reader", REF) is None
        assert not gateway.complete("reader", REF, None)
        gateway.preflight("relay", order)
    ack = normal.submit("relay", order)
    with pytest.raises(TimeoutError, match="ACK_LOST"):
        lost.submit("relay", order)
    for operation in (lost.query, lost.cancel):
        with pytest.raises(ConnectionError, match="DISCONNECTED"):
            operation("relay", REF)

    for gateway in (normal, lost):
        fill = gateway.match("control", REF, "X1", qty, price)
        assert gateway.match("control", REF, "X1", qty, price) == fill
        with pytest.raises(ValueError, match="EXECUTION_CONFLICT"):
            gateway.match("control", REF, "X1", qty, order.price_minor)
    lost.reconnect("control")
    snapshot = normal.query("relay", REF)
    assert snapshot.order == order and snapshot.events == (ack, fill)
    assert snapshot.position_shares == qty
    for _ in range(3):
        recovered = lost.query("reader", REF)
        assert recovered == snapshot and lost.complete("reader", REF, recovered)
        assert lost.replay("reader", REF, (2, 1, 2)) == (fill, ack, fill)
    for packet in (replace(snapshot, events=(fill,)), replace(snapshot, events=(fill, ack)),
                   replace(snapshot, events=(ack, fill, fill)), replace(snapshot, events=(ack, fill + b" ")),
                   replace(snapshot, position_shares=qty + 1)):
        assert not lost.complete("reader", REF, packet)
    first, second = map(json.loads, snapshot.events)
    assert (first["sequence"], first["kind"], first["status"]) == (1, "STATUS", "ACK")
    assert first["order_id"] == second["order_id"] == grant.digest()
    assert first["callback_id"] != second["callback_id"]
    assert second["binding"] == EXAMPLES[order.route]["binding"]
    assert second["market_ref"] == EXAMPLES[order.route]["stages"]["ExecutionReport"]
    assert second["quote_digest"] == sha256(order.raw).hexdigest()
    assert (second["sequence"], second["kind"], second["status"], second["execution_id"]) == (
        2, "FILL", "PARTIAL", "X1")
    assert (second["qty_delta"], second["price_minor"], second["gross_minor"]) == (qty, price, gross)
    assert second["lots"] == (4 if order.route == "US-S" else 1)
    pending = lost.cancel("relay", REF)
    assert lost.cancel("relay", REF) == pending
    assert not lost.complete("relay", REF, snapshot)
    final = lost.confirm_cancel("control", REF)
    assert lost.confirm_cancel("control", REF) == final
    assert lost.query("relay", REF).events == (ack, fill, pending, final)
    assert [json.loads(e)["status"] for e in (pending, final)] == ["CANCEL_PENDING", "CANCELLED"]
    assert lost.match("control", REF, "X1", qty, price) == fill
    with pytest.raises(ValueError, match="NOT_OPEN"):
        lost.match("control", REF, "X2", qty, price)
    record(CASES[order.route], order.route, review.now, "ACK/PARTIAL/CANCEL_PENDING/CANCELLED",
           "/".join(json.loads(e)["status"] for e in lost.query("relay", REF).events),
           order_id=second["order_id"], quote=second["quote_digest"], recovered_orders=1,
           fills=1, shares=qty, gross_minor=gross, currency=second["binding"]["currency"])


def test_three_concurrent_calls_one_order_and_fill_wins_cancel(plan):
    gateway = Gateway(*plan)
    order = plan[1]
    with ThreadPoolExecutor(max_workers=3) as workers:
        responses = list(workers.map(lambda _: gateway.submit("relay", order), range(3)))
    assert len(set(responses)) == 1
    assert gateway.query("reader", REF).events == (responses[0],)
    pending = gateway.cancel("relay", REF)
    qty, price, _ = FILL[order.route]
    partial = gateway.match("control", REF, "X1", qty, price)
    assert gateway.cancel("relay", REF) == pending
    final = gateway.match("control", REF, "X2", order.qty - qty, price)
    with pytest.raises(ValueError, match="NOT_PENDING"):
        gateway.confirm_cancel("control", REF)
    snapshot = gateway.query("relay", REF)
    assert snapshot.events == (responses[0], pending, partial, final)
    assert snapshot.position_shares == order.qty and json.loads(final)["status"] == "FILLED"


def test_business_rejection_is_a_single_source_response(plan):
    gateway = Gateway(*plan, fault="REJECT")
    response = gateway.submit("relay", plan[1])
    assert gateway.submit("relay", plan[1]) == response
    assert gateway.query("relay", REF).events == (response,)
    assert gateway.query("relay", REF).position_shares == 0
    with pytest.raises(ValueError, match="NOT_OPEN"):
        gateway.match("control", REF, "X", *FILL[plan[1].route][:2])
    record("business-reject", plan[1].route, plan[3].now, "SIM_REJECT", json.loads(response)["status"])


@pytest.mark.parametrize("case", [c for c in DATA["sessions"] if c["route"] in STOCKS],
                         ids=lambda c: c["id"])
def test_data_sessions(case):
    route = case["route"]
    raw = wire(quote(route, case))
    args = inputs(route, raw, case["at"])
    expected = "ACK" if case["expect"] == "CONTRACT_VALID" else case["expect"]
    gateway = None
    try:
        gateway = Gateway(*args)
        gateway.refresh("control", replace(args[3], now=case["at"]))
        actual = json.loads(gateway.submit("relay", args[1]))["status"]
    except ValueError as error:
        actual = str(error)
        if gateway:
            assert gateway.query("relay", REF) is None
            with pytest.raises(ValueError, match="FENCED"):
                gateway.submit("relay", args[1])
    record(case["id"], route, case["at"], expected, actual, source=case["as_of"])


@pytest.mark.parametrize("route", OPTIONS)
def test_option_never_constructs_a_source(route):
    # Even a matching synthetic proof cannot turn an option into a stock.
    args = inputs(route)
    with pytest.raises(ValueError) as err:
        Gateway(*args)
    record("direct-" + route, route, args[3].now, "OPTIONS_DISABLED", str(err.value))
    stock = route[:2] + "-S"
    with pytest.raises(ValueError, match="ROUTE_MISMATCH"):
        Gateway(*inputs(stock, args[1].raw, args[3].now))


@pytest.mark.parametrize("field,value", [
    ("environment", "PAPER"), ("account_id", "B"), ("live_enabled", True),
    ("live_enabled", 0), ("allow_options", True), ("allow_options", None),
])
def test_scope_first(plan, field, value):
    with pytest.raises(ValueError, match="CONFIG_UNSAFE"):
        Gateway(replace(plan[0], **{field: value}), None, None, None, None)


@pytest.mark.parametrize("mutation,expected", [
    ("cross-market", "ROUTE_MISMATCH"), ("same-code", "BINDING_MISMATCH"),
    ("calendar_version", "BINDING_MISMATCH"), ("currency", "BINDING_MISMATCH"),
    ("venue", "BINDING_MISMATCH"), ("lots", "QUANTITY_INVALID"),
    ("license", "ENTITLEMENT_MISSING"), ("side", "ORDER_MISMATCH"),
    ("account", "SCOPE_INVALID"), ("stage", "TRACE_MISMATCH"),
])
def test_bad_quote_even_if_digest_matches(plan, mutation, expected):
    route = plan[1].route
    doc = quote(route)
    snapshot = doc["snapshot"]
    foreign = EXAMPLES[other(route)]["binding"]
    if mutation == "cross-market":
        doc = quote(other(route))
        doc["snapshot"]["binding"]["instrument_id"] = snapshot["binding"]["instrument_id"]
    elif mutation == "same-code":
        snapshot["binding"] = dict(foreign, instrument_id=snapshot["binding"]["instrument_id"])
    elif mutation in foreign:
        snapshot["binding"] = dict(snapshot["binding"], **{mutation: foreign[mutation]})
    elif mutation == "license":
        doc["license"] = "MISSING"
    elif mutation == "stage":
        snapshot["stages"] = dict(snapshot["stages"], ExecutionReport="0" * 64)
    elif mutation == "account":
        snapshot["account_id"] = "B"
    elif mutation == "side":
        snapshot["side"] = "SELL"
    else:
        snapshot["lots"] += 1
    at = doc["snapshot"]["as_of"]
    with pytest.raises(ValueError) as err:
        Gateway(*inputs(route, wire(doc), at))
    record(mutation, route, at, expected, str(err.value))


@pytest.mark.parametrize("change", ["raw", "side", "quantity", "price", "route", "ref"])
def test_static_references_do_not_authorize_changed_inputs(plan, change):
    order = plan[1]
    doc = quote(order.route)
    snapshot = doc["snapshot"]
    if change == "side":
        snapshot["side"] = "SELL"
    if change == "quantity":
        snapshot["qty"] *= 2
        snapshot["lots"] *= 2
    if change == "price":
        snapshot["price_minor"] += 5
    altered = replace(order, raw=wire(doc) + (b" " if change == "raw" else b""),
                      qty=snapshot["qty"], lots=snapshot["lots"], price_minor=snapshot["price_minor"],
                      route=other(order.route) if change == "route" else order.route,
                      ref="new" if change == "ref" else REF)
    gateway = Gateway(*plan)
    for action in (gateway.preflight, gateway.submit):
        with pytest.raises(ValueError, match="INTENT_CONFLICT"):
            action("relay", altered)
    assert gateway.query("relay", REF) is None
    response = gateway.submit("relay", order)
    with pytest.raises(ValueError, match="INTENT_CONFLICT"):
        gateway.submit("relay", altered)
    assert gateway.query("relay", REF).events == (response,)


@pytest.mark.parametrize("field,value", [
    ("epoch", 4), ("risk_version", 8), ("grant_digest", "0" * 64),
    ("consumed", False), ("reserved", False), ("healthy", False), ("limits_ok", 1),
    ("entitled", False), ("revoked", True), ("frozen", True), ("halted", True),
])
def test_proof_change_fences_original_attempt(plan, field, value):
    gateway = Gateway(*plan)
    order, review = plan[1], plan[3]
    gateway.preflight("relay", order)
    with pytest.raises(ValueError) as err:
        gateway.refresh("control", replace(review, **{field: value}))
    gateway.refresh("control", review)
    with pytest.raises(ValueError, match="FENCED"):
        gateway.submit("relay", order)
    assert gateway.query("reader", REF) is None
    record("proof-" + field, order.route, review.now, "PROOF_INVALID", str(err.value))


@pytest.mark.parametrize("ms,expected", [
    (None, "CLOCK_UNTRUSTED"), (-1, "CLOCK_REGRESSED"), (4999, "ACK"),
    (5000, "QUOTE_STALE"), (6000, "GRANT_EXPIRED"),
])
def test_clock_at_call(plan, ms, expected):
    gateway = Gateway(*plan)
    order, review = plan[1], plan[3]
    gateway.preflight("relay", order)
    now = offset(review.now, ms) if ms is not None else None
    try:
        gateway.refresh("control", replace(review, now=now))
        actual = json.loads(gateway.submit("relay", order))["status"]
    except ValueError as error:
        actual = str(error)
        if ms is None or ms < 0:
            gateway.refresh("control", review)
        with pytest.raises(ValueError, match="FENCED"):
            gateway.submit("relay", order)
        assert gateway.query("relay", REF) is None
    record("clock-" + str(ms), order.route, now, expected, actual)


def test_access_and_original_reference(plan):
    gateway = Gateway(*plan)
    for session in ("foreign", "wrong-market", "unknown", "reader", "other", "control"):
        with pytest.raises(PermissionError):
            gateway.submit(session, plan[1])
    gateway.submit("relay", plan[1])
    for session in ("foreign", "wrong-market", "unknown", "control"):
        with pytest.raises(PermissionError):
            gateway.query(session, REF)
    with pytest.raises(PermissionError):
        gateway.match("relay", REF, "X1", *FILL[plan[1].route][:2])
    with pytest.raises(PermissionError):
        gateway.cancel("reader", REF)
    with pytest.raises(ValueError, match="REF_MISMATCH"):
        gateway.query("reader", "other")
    with pytest.raises(ValueError, match="SEQUENCE_INVALID"):
        gateway.replay("reader", REF, (True,))
    assert gateway.query("reader", REF).position_shares == 0


def test_invalid_fills_never_change_the_source(plan):
    order = plan[1]
    gateway = Gateway(*plan)
    gateway.submit("relay", order)
    before = gateway.query("reader", REF)
    unit = EXAMPLES[order.route]["binding"]["lot_size"]
    for qty, price in [(True, 1), (unit, True), (0, 1), (unit, order.price_minor + 5),
                       (order.qty + unit, order.price_minor), (unit / 2, 1)]:
        with pytest.raises(ValueError):
            gateway.match("control", REF, "X1", qty, price)
    if order.route == "HK-S":
        with pytest.raises(ValueError, match="QUANTITY_INVALID"):
            gateway.match("control", REF, "X1", 99, 2000)
        with pytest.raises(ValueError, match="PRICE_INVALID"):
            gateway.match("control", REF, "X1", 100, 1999)
    assert gateway.query("reader", REF) == before


def test_lunch_at_call_blocks_even_one_millisecond_later():
    case = next(c for c in DATA["sessions"] if c["id"] == "D2-HK-S-lunch")
    args = inputs("HK-S", wire(quote("HK-S", case)), case["as_of"])
    gateway = Gateway(*args)
    gateway.preflight("relay", args[1])
    with pytest.raises(ValueError, match="SESSION_CLOSED"):
        gateway.refresh("control", replace(args[3], now=case["at"]))
    with pytest.raises(ValueError, match="FENCED"):
        gateway.submit("relay", args[1])
    assert gateway.query("reader", REF) is None


def test_missing_or_rebound_original_proof(plan):
    config, order, grant, review, resolve = plan
    with pytest.raises(ValueError, match="INPUT_MISSING"):
        Gateway(config, order, None, review, resolve)
    with pytest.raises(ValueError, match="GRANT_INVALID"):
        Gateway(config, order, replace(grant, order_digest="0" * 64), review, resolve)
    with pytest.raises(ValueError, match="PROOF_INVALID"):
        Gateway(config, order, replace(grant, attempt_id="other"), review, resolve)
    with pytest.raises(ValueError, match="PROOF_INVALID"):
        Gateway(config, order, grant, None, resolve)
    with pytest.raises(ValueError, match="PROOF_INVALID"):
        Gateway(config, order, grant, replace(review, revoked=True), resolve)


def test_foreign_snapshot_not_current_even_with_identical_ref(plan):
    gateway = Gateway(*plan)
    foreign = inputs(other(plan[1].route))
    other_source = Gateway(*foreign)
    gateway.submit("relay", plan[1])
    other_source.submit("relay", foreign[1])
    alien = other_source.query("reader", REF)
    assert not gateway.complete("reader", REF, alien)
    assert not gateway.complete("reader", REF, replace(alien, order=plan[1]))


def test_lease_expiry_and_reconnect_do_not_renew_proof(plan):
    config, order, grant, review, resolve = plan
    lease_end = offset(review.now, 1)
    grant = replace(grant, lease_end=lease_end)
    review = replace(review, grant_digest=grant.digest())
    gateway = Gateway(config, order, grant, review, resolve)
    gateway.preflight("relay", order)
    with pytest.raises(ValueError, match="GRANT_EXPIRED"):
        gateway.refresh("control", replace(review, now=lease_end))
    gateway.reconnect("control")
    with pytest.raises(ValueError, match="FENCED"):
        gateway.submit("relay", order)
    assert gateway.query("reader", REF) is None


def test_missing_clock_preserves_prior_source_without_new_fills(plan):
    gateway = Gateway(*plan, fault="LOSE_ACK")
    with pytest.raises(TimeoutError, match="ACK_LOST"):
        gateway.submit("relay", plan[1])
    qty, price, _ = FILL[plan[1].route]
    fill = gateway.match("control", REF, "X1", qty, price)
    with pytest.raises(ValueError, match="CLOCK_UNTRUSTED"):
        gateway.refresh("control", replace(plan[3], now=None))
    assert gateway.match("control", REF, "X1", qty, price) == fill
    with pytest.raises(ValueError, match="CLOCK_UNTRUSTED"):
        gateway.match("control", REF, "X2", qty, price)
    gateway.reconnect("control")
    snapshot = gateway.query("reader", REF)
    assert snapshot.events[1:] == (fill,) and snapshot.position_shares == qty
    with pytest.raises(ValueError, match="CLOCK_UNTRUSTED"):
        gateway.cancel("relay", REF)
    assert gateway.query("reader", REF) == snapshot
    assert not gateway.complete("reader", REF, replace(snapshot, order=replace(plan[1], qty=True)))
    gateway.refresh("control", plan[3])
    gateway.cancel("relay", REF)


def test_fixed_order_digest_binds_every_input(plan):
    order = plan[1]
    expected = dict(environment="SIMULATOR", account_id="A", instruction="BUY_LIMIT_DAY",
                    ref=REF, route=order.route, raw=sha256(order.raw).hexdigest(),
                    qty=order.qty, lots=order.lots, price_minor=order.price_minor)
    canonical = json.dumps(expected, sort_keys=True, separators=(",", ":")).encode()
    assert sha256(canonical).hexdigest() == plan[2].order_digest
    for attr in ("qty", "lots", "price_minor"):
        with pytest.raises(ValueError, match="ORDER_INVALID"):
            replace(order, **{attr: True}).digest()


@pytest.mark.parametrize("qty,lots,price,expected", [
    (100, 2, 2000, "QUANTITY_INVALID"), (199, 2, 2000, "QUANTITY_INVALID"),
    (200, 2, 1999, "TICK_INVALID"),
])
def test_hk_stock_units_before_accept(qty, lots, price, expected):
    doc = quote("HK-S")
    doc["snapshot"].update(qty=qty, lots=lots, price_minor=price)
    with pytest.raises(ValueError) as err:
        Gateway(*inputs("HK-S", wire(doc)))
    record("HK-units", "HK-S", doc["snapshot"]["as_of"], expected, str(err.value),
           qty=qty, lots=lots, price_minor=price)
