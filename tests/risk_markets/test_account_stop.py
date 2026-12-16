"""A trusted stop on any market must prevent stock recovery at the old version."""
from dataclasses import replace

import pytest


def reserve(stock):
    result = stock.gate.enter(stock.route, stock.request)
    assert result.primary == "SIM_RESERVED"
    return result


def observe(stock, source, stage, expected, **changes):
    gate = stock.gate
    saved = stock.ctx
    original = gate.audit
    holds = gate.reservations
    stock.ctx = replace(source.ctx, **changes)
    try:
        row = getattr(gate, stage)(source.route, source.request)
    finally:
        stock.ctx = saved
    assert row.primary == expected
    assert row.reserved_delta == 0 and gate.reservations == holds and not gate._checked
    assert gate.audit == original + (row,)
    return row


def assert_blocked(stock, first):
    gate = stock.gate
    holds, audit = gate.reservations, gate.audit
    new = replace(stock.request, key="K2", intent_id="I2")
    for method, req in ((gate.before_call, stock.request), (gate.enter, stock.request),
                        (gate.enter, new)):
        row = method(stock.route, req)
        assert row.primary == "POLICY_MISMATCH" and row.reserved_delta == 0
        assert row.original_hash == (None if req == new else first.request_hash)
        assert gate.reservations == holds and not gate._checked
        audit += (row,)
        assert gate.audit == audit
    return new


@pytest.mark.parametrize("stage", ["preview", "enter", "before_call"])
@pytest.mark.parametrize("route", ["stock", "US-C", "US-P", "HK-C", "HK-P"])
@pytest.mark.parametrize("flag,reason", [("revoked", "AUTH_EXPIRED"), ("kill_switch", "KILL_SWITCH")])
@pytest.mark.parametrize("clock", ["valid", None, "invalid"])
def test_account_stop(stock, scenario, stage, route, flag, reason, clock):
    first = reserve(stock)
    source = stock if route == "stock" else scenario(route)
    expected = reason if route == "stock" else "OPTIONS_DISABLED"
    changes = {flag: True}
    if clock != "valid":
        changes["now"] = clock
        expected = "CLOCK_UNTRUSTED"
    row = observe(stock, source, stage, expected, **changes)
    assert row.at == (source.ctx.now if clock == "valid" else None)
    assert_blocked(stock, first)


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize("fault", ["revoked", "frozen", "connected", "kill_switch", "clock_only"])
def test_recovery_needs_new_version_and_new_keys(stock, version, fault):
    first = reserve(stock)
    flags = {} if fault == "clock_only" else {fault: fault != "connected"}
    observe(stock, stock, "before_call", "CLOCK_UNTRUSTED", now=None, risk_version=version,
            mandate=replace(stock.ctx.mandate, risk_version=version), **flags)
    assert_blocked(stock, first)
    stock.change(risk_version=version)
    stock.mandate(risk_version=version)
    fresh = assert_blocked(stock, first)
    stock.change(risk_version=version + 1)
    stock.mandate(risk_version=version + 1)
    gate = stock.gate
    assert gate.before_call(stock.route, stock.request).primary == "POLICY_MISMATCH"
    assert gate.enter(stock.route, fresh).primary == "SIM_RESERVED"
    assert gate.before_call(stock.route, fresh).primary == "SIM_RECHECKED"
    assert len(gate.reservations) == 2 and gate._checked == {fresh.intent_id}


@pytest.mark.parametrize("route", ["stock", "US-C", "HK-P"])
@pytest.mark.parametrize("field,value,reason", [
    ("permitted", False, "FORBIDDEN"), ("trusted_source", False, "FORBIDDEN"),
    ("account_id", "B", "SCOPE_INVALID"), ("environment", "OTHER", "SCOPE_INVALID"),
])
def test_untrusted_stop_cannot_advance_version(stock, scenario, route, field, value, reason):
    reserve(stock)
    source = stock if route == "stock" else scenario(route)
    session = source.ctx.session
    boundary = replace(session.boundary, **{field: value})
    observe(stock, source, "enter", reason, now=None, risk_version=9, revoked=True,
            session=replace(session, boundary=boundary))
    assert stock.gate.before_call(stock.route, stock.request).primary == "SIM_RECHECKED"


def test_option_version_is_account_wide(stock, option):
    first = reserve(stock)
    observe(stock, option, "preview", "OPTIONS_DISABLED", risk_version=2)
    fresh = assert_blocked(stock, first)
    stock.change(risk_version=2)
    stock.mandate(risk_version=2)
    assert stock.gate.enter(stock.route, fresh).primary == "SIM_RESERVED"
    # A late stop for version 1 must not invalidate the fresh authorization.
    observe(stock, option, "enter", "OPTIONS_DISABLED", revoked=True)
    assert stock.gate.before_call(stock.route, fresh).primary == "SIM_RECHECKED"


def test_missing_version_stop_is_not_lost_or_counted_twice(stock):
    first = reserve(stock)
    for _ in range(2):
        observe(stock, stock, "enter", "POLICY_MISMATCH", revoked=True, risk_version=None)
    fresh = assert_blocked(stock, first)
    stock.change(risk_version=2)
    stock.mandate(risk_version=2)
    assert stock.gate.enter(stock.route, fresh).primary == "SIM_RESERVED"
