import json
from dataclasses import replace
from pathlib import Path

import pytest

from backend.core.markets.trial import trial
from backend.options.chain import Context


CASES = json.loads(Path(__file__).with_name("trials.json").read_bytes())
EXAMPLES = json.loads(Path("contracts/market-v2/examples.json").read_bytes())
CONTEXT = Context("SIMULATOR", "A", True, True, True, "2.0.0", False, False)


def wire(obj):
    return json.dumps(obj).encode()


def patch(raw, **changes):
    return wire(json.loads(raw) | changes)


@pytest.fixture(params=CASES)
def sample(request):
    route = request.param
    case = CASES[route]
    snapshot = EXAMPLES[route]
    base = dict(contract_id=route, currency=case["currency"], trace_id=snapshot["trace_id"],
                calendar_version=case["calendar"], source="OFFLINE_SAMPLE")
    fields = ("event_id", "kind", "at", "contracts", "reverses")
    history = tuple(wire(base | dict(zip(fields, row))) for row in case["history"])
    return route, wire(snapshot), history


def test_trial_lines(sample, account):
    route, raw, history = sample
    case = CASES[route]
    terms = json.loads(raw)["binding"]["terms"]
    assert (terms["multiplier"], terms["deliverable"]["qty"]) == (
        case["multiplier"], case["deliverable"])
    initial = account.step()
    for count in range(1, 4):
        result = trial(route, raw, history * count, context=CONTEXT)
        assert result.reason is None
        assert result.originals == history * count
        assert result.currency == case["currency"] and result.underlying == route[:2] + "-S"
        actual = [[v.remaining, v.premium_minor, v.strike_minor, v.shares] for v in result.lines]
        print("CORE02", route, case["calendar"], "expected", case["expected"], "actual", actual)
        assert actual == case["expected"]
    assert account.step() == initial and account.audit() == []


@pytest.mark.parametrize("fault,code", [
    (lambda h: h[1:], "POSITION_MISSING"),
    (lambda h: (patch(h[0], currency="EUR"),), "BINDING_MISMATCH"),
    (lambda h: (patch(h[0], trace_id="other"),), "BINDING_MISMATCH"),
    (lambda h: (patch(h[0], contract_id="US-S"),), "BINDING_MISMATCH"),
    (lambda h: (patch(h[0], source="LOCAL_SIM"),), "BINDING_MISMATCH"),
    (lambda h: (patch(h[0], action="submit"),), "BINDING_MISMATCH"),
    (lambda h: (b"{}",), "EVENT_INVALID"),
    (lambda h: (patch(h[0], contracts=True),), "EVENT_INVALID"),
    (lambda h: (h[0], patch(h[1], contracts=99)), "SETTLEMENT_INVALID"),
    (lambda h: (h[0], patch(h[1], at=json.loads(h[-1])["at"])), "SETTLEMENT_INVALID"),
    (lambda h: h[:-1] + (patch(h[-1], at=json.loads(h[1])["at"]),), "EXPIRY_INVALID"),
    (lambda h: h[:2] + (patch(h[1], contracts=2),) + h[2:], "EVENT_CONFLICT"),
])
def test_isolate(sample, account, fault, code):
    route, raw, history = sample
    initial = account.step()
    invalid = fault(history)
    result = trial(route, raw, invalid, context=CONTEXT)
    print("CORE02", route, code, result.reason)
    assert result.reason == code and result.originals == invalid
    if code == "EVENT_CONFLICT":
        assert result.lines == trial(route, raw, history[:2], context=CONTEXT).lines
    assert account.step() == initial and account.audit() == []


@pytest.mark.parametrize("field", ["multiplier", "deliverable"])
def test_missing_terms(sample, field):
    route, raw, history = sample
    snapshot = json.loads(raw)
    del snapshot["binding"]["terms"][field]
    with pytest.raises(ValueError, match="OPTION_" + field.upper() + "_INVALID"):
        trial(route, wire(snapshot), history, context=CONTEXT)


def test_fixed_plan_and_denied_context(sample):
    route, raw, history = sample
    with pytest.raises(ValueError, match="PLAN_MISMATCH"):
        trial(route, patch(raw, price_minor=200), history, context=CONTEXT)
    with pytest.raises(ValueError, match="FORBIDDEN"):
        trial(route, raw, history, context=replace(CONTEXT, permitted=False))


def test_reversal_requires_original(sample):
    route, raw, history = sample
    bad = patch(history[1], kind="VOID", event_id="v", reverses="unknown")
    result = trial(route, raw, history[:2] + (bad,), context=CONTEXT)
    assert result.reason == "REVERSAL_INVALID" and len(result.lines) == 2
