"""First codes, exact request identities and observed local side effects by market."""
import json
import sys
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import pytest

from backend.data import market_quotes
from backend.data.outbox import require_scope
from backend.options import market
from backend.risk.markets.checks import Request
from backend.risk.model import Exposure, Limits, Mandate, Portfolio, Session


ROOT = Path(__file__).resolve().parents[2]
V2 = ROOT / "contracts/market-v2"
EXAMPLES = json.loads((V2 / "examples.json").read_bytes())
VECTORS = json.loads((V2 / "vectors.json").read_bytes())
SESSIONS = json.loads((ROOT / "tests/data/market_quotes.json").read_bytes())["sessions"]


def patch(obj, path, value):
    *parents, field = path.split(".")
    for part in parents:
        obj = obj[part]
    assert field in obj
    if value is None:
        del obj[field]
    else:
        obj[field] = value


@pytest.fixture
def observe():
    """Trace backend calls so a new execution or persistence path fails the test."""
    previews, unexpected = [], []
    value_methods = {fn.__code__ for cls in (Exposure, Limits, Mandate, Portfolio, Session)
                     for fn in (cls.__init__, cls.__eq__)}
    allowed = {"backend.data.market_quotes", "backend.options.market", "backend.options.chain",
               "backend.risk.markets.checks", "backend.risk.markets.gate"}

    def trace(frame, event, arg):
        if event != "call" or frame.f_code in value_methods:
            return
        module = frame.f_globals.get("__name__", "")
        if frame.f_code is market.preview_market.__code__:
            previews.append(frame.f_locals["route"])
        if module.startswith("backend.") and module not in allowed:
            if (module, frame.f_code.co_name) != ("backend.data.outbox", "digest"):
                unexpected.append((module, frame.f_code.co_name))

    old = sys.getprofile()
    sys.setprofile(trace)
    try:
        yield previews, unexpected
    finally:
        sys.setprofile(old)


def test_observer_detects_outbox_call(observe):
    require_scope(("SIMULATOR", "A"))
    assert observe[1] == [("backend.data.outbox", "require_scope")]


def check(sim, method, expected, observe, case):
    before = sim.gate.reservations
    checked = set(sim.gate._checked)
    audit = sim.gate.audit
    req = sim.request
    result = method(sim.route, req)
    after = sim.gate.reservations
    assert sim.gate.audit == audit + (result,)
    assert not observe[1]
    assert result.primary == expected
    if type(req) is Request:
        fields = [req.key, req.intent_id, req.strategy_run_id, req.strategy_version, req.expires_at,
                  req.quote_hash, sha256(req.raw).hexdigest()]
        assert result.request_hash == sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()
    if expected == "SIM_RESERVED":
        assert len(after) == 1 and result.reserved_delta == after[0].reserved_cents
    else:
        assert before == after and result.reserved_delta == 0
    if expected != "SIM_RECHECKED":
        assert sim.gate._checked == checked
    if sim.route not in ("US-S", "HK-S"):
        assert not sim.gate._by_key and not sim.gate._by_id
        assert sim.ctx.portfolio is None
    rule = EXAMPLES[sim.route]["binding"]
    print("RISK02", case, sim.route, rule["calendar_version"], result.at, result.stage,
          expected, result.primary, result.request_hash, req.quote_hash, len(after) - len(before),
          result.reserved_delta, len(sim.gate._checked) - len(checked), len(observe[1]), sep="\t")


@pytest.mark.parametrize("case", VECTORS + SESSIONS, ids=lambda c: c["id"])
def test_market(case, scenario, monkeypatch, tmp_path, observe):
    route = case["route"]
    sample = deepcopy(EXAMPLES[case.get("source", route)])
    for path, value in case.get("patch", {}).items():
        patch(sample, path, value)
    if "as_of" in case:
        sample["as_of"] = case["as_of"]
    if "omit" in case:
        rules = json.loads((V2 / "rules.json").read_bytes())
        patch(rules, case["omit"], None)
        (tmp_path / "rules.json").write_text(json.dumps(rules))
        monkeypatch.setattr(market_quotes, "_ROOT", tmp_path)
    sim = scenario(route, sample, case.get("at"))
    original = deepcopy(sim.ctx)
    gate = sim.gate
    if case["expect"] == "CONTRACT_VALID":
        steps = [(gate.preview, "SIM_PREVIEW"), (gate.enter, "SIM_RESERVED"),
                 (gate.enter, "REPLAY"), (gate.before_call, "SIM_RECHECKED")]
    else:
        # Try CALL first, without any prior preview or entry.
        steps = [(method, case["expect"]) for method in
                 (gate.before_call, gate.preview, gate.enter, gate.enter)]
    for method, code in steps:
        check(sim, method, code, observe, case["id"])
    assert sim.ctx == original
    if case["expect"] == "OPTIONS_DISABLED":
        assert observe[0] == [route] * len(steps)


@pytest.mark.parametrize("event", ["EXPIRED", "ASSIGNED", "DELIVERED", "ADJUSTED", "REVERSED"])
def test_lifecycle_cannot_be_request_or_mandate(option, event, observe):
    raw = json.dumps(dict(contract_id=option.route, event=event, qty=1)).encode()
    option.request = replace(option.request, raw=raw)
    option.change(mandate=raw)
    for method in (option.gate.enter, option.gate.before_call):
        check(option, method, "SNAPSHOT_MISSING", observe, event)


def test_no_cross_route_claim(option, scenario, observe):
    stock = scenario(option.route[:2] + "-S")
    assert stock.gate.enter(stock.route, stock.request).primary == "SIM_RESERVED"
    before = stock.gate.reservations
    stock.change(history=option.ctx.history)
    assert stock.gate.before_call(option.route, option.request).primary == "QUOTE_FUTURE"
    stock.change(now=option.ctx.now)
    assert stock.gate.before_call(option.route, option.request).primary == "OPTIONS_DISABLED"
    assert stock.gate.before_call(stock.route, option.request).primary == "INTENT_CONFLICT"
    assert stock.gate.reservations == before
    assert not observe[1]


@pytest.mark.parametrize("issue,code", [("series", "SCHEMA_INVALID"), ("age", "QUOTE_STALE")])
def test_option_restrictions(option, observe, issue, code):
    if issue == "series":
        sample = json.loads(option.request.raw)
        sample["snapshot"]["binding"]["terms"]["series"] = "UNSUPPORTED"
        option.request = replace(option.request, raw=json.dumps(sample).encode())
    else:
        option.change(now=option.ctx.now.replace(":00.000Z", ":05.000Z"))
    for method in (option.gate.before_call, option.gate.enter, option.gate.enter):
        check(option, method, code, observe, issue)
