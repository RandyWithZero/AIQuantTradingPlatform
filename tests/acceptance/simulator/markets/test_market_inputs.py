from dataclasses import asdict, replace

import pytest

from backend.data.market_quotes import screen
from backend.simulator.markets.evidence import Config
from tests.risk_markets.conftest import shift

from .plan import HERE, OPTIONS, QUOTES, STOCKS, quote, report, risk, rows


@pytest.mark.parametrize("case", QUOTES)
def test_market_and_risk(case, custody):
    row = QUOTES[case]
    route, at = row["route"], row["at"]
    raw = quote(case)
    try:
        observed = screen(route, at, raw).contract_status
    except ValueError as exc:
        observed = str(exc)
    s = risk(route, case)
    g = s.gate
    preview = g.preview(route, s.request)
    expected = row["expected"]
    wanted = "SIM_PREVIEW" if expected == "CONTRACT_VALID" else expected
    if route in OPTIONS or expected != "CONTRACT_VALID":
        g.enter(route, s.request)
        g.before_call(route, s.request)
    report(case, data=observed, expected=expected, audit=list(map(asdict, g.audit)),
           reservations=len(g.reservations))
    assert observed == expected
    assert preview.primary == wanted
    assert all(d.primary == wanted and d.reserved_delta == 0 for d in g.audit)
    assert not g.reservations


@pytest.mark.parametrize("route", OPTIONS)
def test_preview_replay(route, custody):
    s = risk(route)
    g = s.gate
    for _ in range(3):
        for check in (g.preview, g.enter, g.before_call):
            result = check(route, s.request)
            assert result.primary == "OPTIONS_DISABLED" and result.reserved_delta == 0
            assert not g.reservations
        with pytest.raises(ValueError, match="^OPTIONS_DISABLED$"):
            Config("SIMULATOR", "A", False, False, route).check()
    report(route + "-PREVIEW", audit=list(map(asdict, g.audit)), holds=len(g.reservations))


@pytest.mark.parametrize("route", STOCKS)
@pytest.mark.parametrize("case", ["4999", "5000", "STALE-CALL", "CHANGED", "HIGH", "REVOKE",
                                  "SIDE", "TIME", "EXPIRED", "CALL-TICK", "CALL-SESSION"])
def test_stock_boundary(route, case):
    if case == "CALL-SESSION" and route == "US-S":
        # New York close, versus the Hong Kong midday break.
        bad = "D2-US-S-close"
    else:
        bad = "D2-HK-S-lunch"
    s = risk(route)
    g, req = s.gate, s.request
    us = route == "US-S"
    amount = 10000 if us else 400000
    entry = case in ("4999", "5000", "SIDE", "TIME", "EXPIRED")
    if not entry:
        created = g.enter(route, req)
        assert (created.primary, created.reserved_delta) == ("SIM_RESERVED", amount)
        [binding] = rows("binding", route)
        assert created.request_hash == binding["risk_sha256"]
    held = g.reservations

    if case in ("4999", "5000", "STALE-CALL", "EXPIRED"):
        ms = 4999 if case == "4999" else 5000
        if case == "EXPIRED":
            ms = 1
            s.mandate(expires_at=shift(s.ctx.now, ms))
        s.change(now=shift(s.ctx.now, ms))
        s.position(as_of=s.ctx.now)
        (g.enter if entry else g.before_call)(route, req)
        expected = {"4999": "SIM_RESERVED", "EXPIRED": "AUTH_EXPIRED"}.get(case, "QUOTE_STALE")
    elif case in ("SIDE", "TIME"):
        s.change(now=shift(s.ctx.now, 1))
        g.enter(route, replace(req, raw=(HERE / "query" / f"{route}-{case}.json").read_bytes()))
        expected = "AUTH_SCOPE_MISMATCH" if case == "SIDE" else "QUOTE_MISMATCH"
    elif case == "REVOKE":
        stop = risk(route[:2] + "-P")
        original = s.ctx
        s.ctx = replace(stop.ctx, now=None, risk_version=2, revoked=True)
        assert g.preview(stop.route, stop.request).primary == "CLOCK_UNTRUSTED"
        s.ctx = original
        g.before_call(route, req)
        g.enter(route, req)
        g.enter(route, replace(req, key="new", intent_id="new-I"))
        expected = "POLICY_MISMATCH"
        assert all(d.primary == expected for d in g.audit[-3:])
    else:
        if case == "HIGH":
            fresh = risk(route)
            fresh.mandate(limits=replace(fresh.ctx.mandate.limits, order_cents=amount))
            changed = fresh.query(price_minor=1001 if us else 2005)
            rejected = fresh.gate.enter(route, changed)
            assert rejected.primary == "LIMIT_EXCEEDED" and not fresh.gate.reservations
            report(route + "-HIGH-ENTRY", audit=asdict(rejected))
        elif case == "CHANGED":
            changed = s.query(qty=9 if us else 100, lots=9 if us else 1)
        else:
            changed = replace(req, raw=quote(route + "-OFFTICK" if case == "CALL-TICK" else bad))
        assert g.enter(route, changed).primary == "INTENT_CONFLICT"
        g.before_call(route, changed)
        expected = "INTENT_CONFLICT"
    report(route + "-" + case, audit=list(map(asdict, g.audit)), holds=list(map(asdict, g.reservations)))
    assert g.audit[-1].primary == expected
    if case == "4999":
        assert len(g.reservations) == 1 and g.audit[-1].reserved_delta == amount
    else:
        assert g.reservations == held and g.audit[-1].reserved_delta == 0
