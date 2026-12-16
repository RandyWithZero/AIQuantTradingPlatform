"""Adversarial synthetic replays at both boundaries. No executor or order transport."""
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
from hashlib import sha256
from threading import Barrier

import pytest

from backend.risk.markets.checks import recovery_access
from backend.risk.markets.gate import MarketGate
from backend.risk.model import Exposure, Session


def shift(at, ms):
    instant = datetime.fromisoformat(at) + timedelta(milliseconds=ms)
    return instant.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def exercise(sim, method, req, expected):
    before = sim.gate.reservations
    result = method(sim.route, req)
    after = sim.gate.reservations
    assert sim.gate.audit[-1] == result
    print("CHECK", sim.route, result.stage, result.at, expected, result.primary,
          result.request_hash, result.original_hash, len(after) - len(before), result.reserved_delta)
    assert result.primary == expected
    if expected != "SIM_RESERVED":
        assert after == before and result.reserved_delta == 0
    return result


@pytest.fixture(params=["ENTRY", "CALL"])
def boundary(stock, request):
    if request.param == "CALL":
        exercise(stock, stock.gate.enter, stock.request, "SIM_RESERVED")
        return stock.gate.before_call
    return stock.gate.enter


@pytest.mark.parametrize("field,value,expected", [
    ("frozen", True, "ACCOUNT_FROZEN"), ("frozen", None, "ACCOUNT_FROZEN"),
    ("kill_switch", True, "KILL_SWITCH"), ("connected", False, "HEALTH_UNKNOWN"),
    ("reconciled", None, "HEALTH_UNKNOWN"), ("healthy", False, "HEALTH_UNKNOWN"),
    ("revoked", True, "AUTH_EXPIRED"), ("strategy_enabled", False, "POLICY_MISMATCH"),
    ("risk_version", True, "POLICY_MISMATCH"), ("policy_hash", None, "POLICY_MISMATCH"),
    ("clock_skew_ms", 1, "CLOCK_UNTRUSTED"), ("now", "bad", "CLOCK_UNTRUSTED"),
    ("history", (), "SNAPSHOT_MISSING"), ("entitled", False, "ENTITLEMENT_MISSING"),
    ("portfolio", None, "PORTFOLIO_UNKNOWN"), ("mandate", None, "AUTH_SCOPE_MISMATCH"),
])
def test_stop(stock, boundary, field, value, expected):
    stock.change(**{field: value})
    exercise(stock, boundary, stock.request, expected)
    for op in ("CANCEL", "RECONCILE"):
        session = Session(stock.ctx.session.boundary, "ops", "RECOVERY", op)
        assert recovery_access(session, op)
        assert not recovery_access(replace(session, role="RISK"), op)
        assert not recovery_access(session, "ENTRY")


@pytest.mark.parametrize("field,value,code", [
    ("environment", "OTHER", "SCOPE_INVALID"), ("account_id", "B", "SCOPE_INVALID"),
    ("permitted", False, "FORBIDDEN"), ("trusted_source", False, "FORBIDDEN"),
    ("scope_matches", False, "FORBIDDEN"), ("live_enabled", None, "CONFIG_UNSAFE"),
    ("allow_options", None, "CONFIG_UNSAFE"), ("schema_version", "1.0.0", "VERSION_INVALID"),
])
def test_session(stock, boundary, field, value, code):
    session = stock.ctx.session
    stock.change(session=replace(session, boundary=replace(session.boundary, **{field: value})))
    exercise(stock, boundary, stock.request, code)


@pytest.mark.parametrize("field,value", [
    ("scope", ("SIMULATOR", "B")), ("market", "UNKNOWN"), ("instrument", "UNKNOWN"),
    ("currency", "EUR"), ("strategy_version", ""), ("strategy_run_id", "other"),
    ("security_type", "OPTION"), ("side", "SELL"), ("order_type", "MARKET"),
    ("tick_cents", True), ("fee_cents", 1),
])
def test_wrong_mandate(stock, boundary, field, value):
    stock.mandate(**{field: value})
    exercise(stock, boundary, stock.request, "AUTH_SCOPE_MISMATCH")


@pytest.mark.parametrize("field,value,expected", [
    ("cash_cents", 9999, "LIMIT_EXCEEDED"), ("shares", 600, "LIMIT_EXCEEDED"),
    ("daily_loss_cents", 5000, "LIMIT_EXCEEDED"), ("drawdown_cents", 10000, "LIMIT_EXCEEDED"),
    ("recent_orders", 5, "LIMIT_EXCEEDED"), ("currency", "EUR", "PORTFOLIO_UNKNOWN"),
    ("complete", False, "PORTFOLIO_UNKNOWN"), ("reserved_cents", 1, "RESERVATION_MISMATCH"),
    ("cash_cents", True, "PORTFOLIO_UNKNOWN"), ("outstanding", None, "PORTFOLIO_UNKNOWN"),
])
def test_portfolio(stock, boundary, field, value, expected):
    stock.position(**{field: value})
    exercise(stock, boundary, stock.request, expected)


@pytest.mark.parametrize("limit", ["order_shares", "order_cents", "total_shares", "exposure_cents",
                                   "concentration_bps", "spread_cents", "orders_per_minute"])
def test_limits(stock, limit):
    stock.mandate(limits=replace(stock.ctx.mandate.limits, **{limit: 0}))
    exercise(stock, stock.gate.enter, stock.request, "LIMIT_EXCEEDED")


def test_outstanding(stock, boundary):
    m = stock.ctx.mandate
    row = Exposure(m.scope, "other", "hold", m.instrument, m.currency, "OPEN", 100, 1000, 100000)
    stock.position(outstanding=(row, replace(row, reservation_id="alias")), reserved_cents=100000)
    exercise(stock, boundary, stock.request, "EXPOSURE_UNKNOWN")
    stock.position(outstanding=(replace(row, state="UNKNOWN"),))
    exercise(stock, boundary, stock.request, "EXPOSURE_UNKNOWN")
    stock.position(outstanding=(row, row), shares=500)
    exercise(stock, boundary, stock.request, "LIMIT_EXCEEDED")
    stock.position(shares=300)
    expected = "SIM_RECHECKED" if stock.gate.reservations else "SIM_RESERVED"
    exercise(stock, boundary, stock.request, expected)


@pytest.mark.parametrize("age", [-1, 4999, 5000, 5001])
def test_quote_window(stock, boundary, age):
    now = shift(stock.ctx.now, age)
    stock.change(now=now)
    stock.position(as_of=now)
    code = "SIM_RECHECKED" if stock.gate.reservations else "SIM_RESERVED"
    if age < 0:
        code = "CLOCK_UNTRUSTED" if stock.gate.reservations else "QUOTE_FUTURE"
    elif age >= 5000:
        code = "QUOTE_STALE"
    exercise(stock, boundary, stock.request, code)


def test_clock_and_mandate_equality(stock, boundary):
    stock.position(as_of=shift(stock.ctx.now, -5000))
    exercise(stock, boundary, stock.request, "POSITIONS_STALE")
    stock.position(as_of=stock.ctx.now)
    stock.mandate(expires_at=stock.ctx.now)
    exercise(stock, boundary, stock.request, "AUTH_EXPIRED")


def test_request_expiry(stock):
    req = replace(stock.request, expires_at=shift(stock.ctx.now, 1))
    exercise(stock, stock.gate.enter, req, "SIM_RESERVED")
    stock.change(now=req.expires_at)
    exercise(stock, stock.gate.before_call, req, "AUTH_EXPIRED")
    exercise(stock, stock.gate.enter, replace(req, key="K2", intent_id="I2"), "AUTH_EXPIRED")


@pytest.mark.parametrize("field", ["side", "price_minor", "qty", "as_of"])
def test_same_static_reference(stock, field):
    gate, req = stock.gate, stock.request
    sample = json.loads(req.raw)["snapshot"]
    exercise(stock, gate.before_call, req, "DECISION_MISSING")
    first = exercise(stock, gate.enter, req, "SIM_RESERVED")
    changes = {
        "side": dict(side="SELL"),
        "price_minor": dict(price_minor=sample["price_minor"] + 5),
        "qty": dict(qty=sample["qty"] * 2, lots=sample["lots"] * 2),
        "as_of": dict(as_of=shift(stock.ctx.now, 1)),
    }[field]
    altered = stock.query(**changes)
    if field == "as_of":
        doc = json.loads(altered.raw)
        doc.update(received_at=changes["as_of"], available_at=changes["as_of"])
        altered = replace(altered, raw=json.dumps(doc).encode())
        stock.change(now=changes["as_of"])
    assert json.loads(altered.raw)["snapshot"]["stages"] == sample["stages"]
    for method in (gate.enter, gate.before_call):
        result = exercise(stock, method, altered, "INTENT_CONFLICT")
        assert result.request_hash != result.original_hash == first.request_hash
    for collision in (replace(req, key="K2"), replace(req, intent_id="I2")):
        exercise(stock, gate.enter, collision, "INTENT_CONFLICT")
    exercise(stock, gate.enter, req, "REPLAY")
    exercise(stock, gate.before_call, req, "SIM_RECHECKED")
    exercise(stock, gate.before_call, req, "ALREADY_CHECKED")
    fresh = replace(altered, key="K2", intent_id="I2")
    if field == "as_of":
        exercise(stock, gate.enter, fresh, "QUOTE_MISMATCH")
        stock.change(history=(altered.raw,))
        fresh = replace(fresh, quote_hash=sha256(altered.raw).hexdigest())
    exercise(stock, gate.enter, fresh, "AUTH_SCOPE_MISMATCH" if field == "side" else "SIM_RESERVED")


def test_quote_binding(stock, boundary):
    raw = stock.request.raw
    stock.change(history=(raw + b" ",))
    exercise(stock, boundary, stock.request, "QUOTE_MISMATCH")
    stock.change(history=(raw, raw + b" "))
    exercise(stock, boundary, stock.request, "SNAPSHOT_CONFLICT")
    book = json.loads(raw)
    book["ask_minor"] += 5
    stock.change(history=(json.dumps(book).encode(),))
    exercise(stock, boundary, stock.request, "QUOTE_MISMATCH")


@pytest.mark.parametrize("field,value,reason", [
    ("revoked", True, "AUTH_EXPIRED"), ("connected", False, "HEALTH_UNKNOWN"),
    ("kill_switch", True, "KILL_SWITCH"), ("frozen", True, "ACCOUNT_FROZEN"),
])
def test_epoch_change(stock, field, value, reason):
    exercise(stock, stock.gate.enter, stock.request, "SIM_RESERVED")
    stock.change(**{field: value})
    exercise(stock, stock.gate.before_call, stock.request, reason)
    stock.change(**{field: not value})
    exercise(stock, stock.gate.before_call, stock.request, "POLICY_MISMATCH")
    stock.change(risk_version=2)
    stock.mandate(risk_version=2)
    exercise(stock, stock.gate.before_call, stock.request, "POLICY_MISMATCH")
    exercise(stock, stock.gate.enter, replace(stock.request, key="K2", intent_id="I2"), "SIM_RESERVED")
    stock.change(risk_version=1)
    stock.mandate(risk_version=1)
    exercise(stock, stock.gate.before_call, stock.request, "POLICY_MISMATCH")


def test_last_slot(stock):
    qty = json.loads(stock.request.raw)["snapshot"]["qty"]
    stock.mandate(limits=replace(stock.ctx.mandate.limits, total_shares=qty))
    start = Barrier(8)

    def submit(i):
        req = replace(stock.request, key=f"K{i}", intent_id=f"I{i}")
        start.wait(timeout=5)
        return stock.gate.enter(stock.route, req).primary

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(submit, range(8)))
    assert results.count("SIM_RESERVED") == 1 and results.count("LIMIT_EXCEEDED") == 7
    assert len(stock.gate.reservations) == 1 and len(stock.gate.audit) == 8
    assert stock.gate.reservations[0].shares == qty


def test_reader_failure(stock):
    def unavailable(stage, route):
        raise RuntimeError("unavailable")

    gate = MarketGate(unavailable)
    assert gate.enter(stock.route, stock.request).primary == "EVIDENCE_UNAVAILABLE"
    assert not gate.reservations


def test_invalid_wire(stock):
    raw = stock.request.raw
    for bad in (raw.replace(b'{"adjustment_version"', b'{"delayed":false,"adjustment_version"'),
                raw.replace(b'"price_minor": 1000', b'"price_minor": 1000.5')
                if stock.route == "US-S" else raw.replace(b'"qty": 200', b'"qty": 199')):
        exercise(stock, stock.gate.enter, replace(stock.request, raw=bad),
                 "QUANTITY_INVALID" if b'"qty": 199' in bad else "SCHEMA_INVALID")


def test_lifecycle_cannot_authorize_stock(stock, boundary):
    stock.change(mandate=b'{"event":"ASSIGNED","contract_id":"US-C"}')
    exercise(stock, boundary, stock.request, "AUTH_SCOPE_MISMATCH")


def test_current_quote_must_match_query(stock, boundary):
    # An attacker cannot edit the embedded book while citing an unmodified trusted hash.
    book = json.loads(stock.request.raw)
    book["ask_minor"] += 5
    changed = replace(stock.request, raw=json.dumps(book).encode())
    code = "INTENT_CONFLICT" if stock.gate.reservations else "QUOTE_MISMATCH"
    exercise(stock, boundary, changed, code)


def test_stock_cash_and_units(stock):
    shares, cost = {"US-S": (10, 10000), "HK-S": (200, 400000)}[stock.route]
    stock.position(cash_cents=cost - 1)
    exercise(stock, stock.gate.enter, stock.request, "LIMIT_EXCEEDED")
    stock.position(cash_cents=cost * 2)
    result = exercise(stock, stock.gate.enter, stock.request, "SIM_RESERVED")
    hold, = stock.gate.reservations
    assert result.reserved_delta == hold.reserved_cents == cost
    assert hold.shares == shares and hold.currency == stock.ctx.portfolio.currency
    stock.position(cash_cents=cost - 1)
    exercise(stock, stock.gate.before_call, stock.request, "LIMIT_EXCEEDED")
