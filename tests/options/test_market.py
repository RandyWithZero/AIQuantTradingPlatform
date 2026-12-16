"""Replay the ADR 0003 option subset against the offline reader, independent of v1."""

import json
import sys
from copy import deepcopy
from dataclasses import asdict, replace
from hashlib import sha256
from pathlib import Path

import pytest

from backend.options import market
from backend.options.chain import Context, Rejected, preview_option


ROOT = Path(__file__).resolve().parents[2]
V2 = ROOT / "contracts/market-v2"
FIXTURES = ROOT / "fixtures/synthetic/options"
PLAN = json.loads((FIXTURES / "market.json").read_bytes())
CONTEXT = Context(**PLAN["context"])
EXPECTED = {case["route"]: case for case in PLAN["cases"]}
EXAMPLES = json.loads((V2 / "examples.json").read_bytes())
VECTORS = [v for v in json.loads((V2 / "vectors.json").read_bytes()) if v["route"] in EXPECTED]
DISABLED = "OPTIONS_DISABLED"


def read(route, sample, context=CONTEXT):
    return market.preview_market(json.dumps(sample), route=route, context=context)


def patch(obj, path, value):
    *parents, field = path.split(".")
    for key in parents:
        obj = obj[key]
    assert field in obj
    if value is None:
        del obj[field]
    else:
        obj[field] = value


def test_fixed_plan():
    assert set(EXPECTED) == {"US-C", "US-P", "HK-C", "HK-P"}
    assert len(VECTORS) == len({v["id"] for v in VECTORS}) == 149
    assert {v["id"] for v in VECTORS if not v["patch"] and v["expect"] == DISABLED} == {
        case["id"] for case in EXPECTED.values()
    }


@pytest.fixture
def observe_calls():
    """Count calls at the synchronous options boundary, including rejected reads."""
    entries = []
    other_backend = []

    def observe(frame, event, arg):
        if event != "call":
            return
        if frame.f_code is market.preview_market.__code__:
            entries.append(frame.f_locals["route"])
        module = frame.f_globals.get("__name__", "")
        if module.startswith("backend.") and not module.startswith("backend.options."):
            other_backend.append((module, frame.f_code.co_name))

    previous = sys.getprofile()
    sys.setprofile(observe)
    try:
        yield entries, other_backend
    finally:
        sys.setprofile(previous)


@pytest.mark.parametrize("case", VECTORS, ids=lambda v: v["id"])
def test_option_vector(case, monkeypatch, tmp_path, observe_calls):
    route = case["route"]
    sample = deepcopy(EXAMPLES[case.get("source", route)])
    for path, value in case["patch"].items():
        patch(sample, path, value)
    if "omit" in case:
        rules = json.loads((V2 / "rules.json").read_bytes())
        patch(rules, case["omit"], None)
        (tmp_path / "rules.json").write_text(json.dumps(rules))
        monkeypatch.setattr(market, "_ROOT", tmp_path)

    raw = json.dumps(sample)
    results = []
    for _ in range(3):
        try:
            row = market.preview_market(raw, route=route, context=CONTEXT)
        except Rejected as exc:
            assert case["expect"] != DISABLED
            assert exc.reasons[0] == case["expect"]
            results.append(exc.reasons)
        else:
            assert row.status == case["expect"] == DISABLED
            expected = EXPECTED[route]
            assert (row.contract_id, row.trace_id, row.as_of, row.side) == (
                route, sample["trace_id"], sample["as_of"], sample["side"])
            assert asdict(row.terms) == sample["binding"]["terms"]
            assert (row.terms.right, row.currency, row.premium_total_minor, row.deliverable_shares) == (
                expected["right"], expected["currency"],
                expected["premium_total_minor"], expected["deliverable_shares"])
            if case["id"] == expected["id"]:
                assert row.side == expected["side"]
            results.append(row)
    assert results[0] == results[1] == results[2]
    entries, other_backend = observe_calls
    assert entries == [route] * 3
    assert not other_backend
    actual = results[0]
    print("REPLAY", case["id"], case["expect"],
          actual[0] if isinstance(actual, tuple) else actual.status,
          len(entries), len(other_backend))


@pytest.mark.parametrize("route", EXPECTED)
def test_changed_query_same_static_reference(route):
    sample = EXAMPLES[route]
    row = read(route, sample)
    binding = sample["binding"]
    for key in ("market", "venue", "instrument_id", "calendar_id", "calendar_version",
                "qty_unit", "quote_unit", "tick_minor"):
        assert getattr(row, key) == binding[key]
    assert row.zone == ("America/New_York" if row.market == "US" else "Asia/Hong_Kong")
    assert row.price_minor == sample["price_minor"] and row.qty == sample["qty"]
    price = 999999995 if row.market == "US" else 999999998
    changed = dict(sample, qty=999999999, lots=999999999, price_minor=price,
                   side="SELL" if row.side == "BUY" else "BUY")
    new = read(route, changed)
    assert new.side == changed["side"]
    assert new.premium_total_minor == price * 999999999 * row.terms.multiplier
    assert new.deliverable_shares == 999999999 * row.terms.deliverable.qty
    assert new.status == row.status == DISABLED
    assert read(route, sample) == row


@pytest.mark.parametrize("route", EXPECTED)
def test_top_level_and_stage_closure(route):
    sample = EXAMPLES[route]
    for stage in sample["stages"]:
        with pytest.raises(Rejected, match="TRACE_MISMATCH"):
            read(route, dict(sample, stages={**sample["stages"], stage: "0" * 64}))
    for key in ("price_minor", "qty", "lots", "stages", "side", "as_of"):
        with pytest.raises(Rejected, match="SCHEMA_INVALID"):
            read(route, {k: v for k, v in sample.items() if k != key})
    for key, value in (("live_enabled", True), ("allow_options", True), ("authorization_id", "x"),
                       ("qty", True), ("price_minor", float(sample["price_minor"])),
                       ("lots", 1.0), ("as_of", "2026-02-30T13:35:00.000Z")):
        with pytest.raises(Rejected, match="SCHEMA_INVALID"):
            read(route, {**sample, key: value})
    with pytest.raises(Rejected, match="TRACE_MISMATCH"):
        read(route, dict(sample, trace_id=EXAMPLES["US-S"]["trace_id"]))


@pytest.mark.parametrize("route", ["US-P", "HK-P"])
def test_rehashed_swapped_terms_cannot_replace_independent_rules(route):
    sample = deepcopy(EXAMPLES[route])
    terms = sample["binding"]["terms"]
    terms["multiplier"], terms["deliverable"]["qty"] = terms["deliverable"]["qty"], terms["multiplier"]
    static = {k: sample[k] for k in ("schema_version", "environment", "account_id",
                                    "trace_id", "contract_id", "binding")}
    digest = sha256(json.dumps(static, separators=(",", ":"), sort_keys=True).encode()).hexdigest()
    sample["stages"] = dict.fromkeys(sample["stages"], digest)
    with pytest.raises(Rejected, match="BINDING_MISMATCH"):
        read(route, sample)


@pytest.mark.parametrize("route", EXPECTED)
def test_missing_or_invalid_terms(route):
    sample = deepcopy(EXAMPLES[route])
    terms = sample["binding"]["terms"]
    delivery = terms["deliverable"]
    for bad in (False, 0, -1, 1.0, "1", None, 1000000000):
        terms["multiplier"] = bad
        with pytest.raises(Rejected, match="OPTION_MULTIPLIER_INVALID"):
            read(route, sample)
        terms["multiplier"] = EXAMPLES[route]["binding"]["terms"]["multiplier"]
        terms["deliverable"] = dict(delivery, qty=bad)
        with pytest.raises(Rejected, match="OPTION_DELIVERABLE_INVALID"):
            read(route, sample)
    del terms["multiplier"]
    terms["deliverable"] = delivery
    with pytest.raises(Rejected, match="OPTION_MULTIPLIER_INVALID"):
        read(route, sample)
    del terms["deliverable"]
    with pytest.raises(Rejected) as error:
        read(route, sample)
    assert error.value.reasons == ("OPTION_MULTIPLIER_INVALID", "OPTION_DELIVERABLE_INVALID")


@pytest.mark.parametrize("route,before,start", [
    ("US-C", "2026-03-06T04:59:59.999Z", "2026-03-06T05:00:00.000Z"),
    ("US-P", "2026-03-09T03:59:59.999Z", "2026-03-09T04:00:00.000Z"),
    ("HK-C", "2026-03-05T15:59:59.999Z", "2026-03-05T16:00:00.000Z"),
    ("HK-P", "2026-03-08T15:59:59.999Z", "2026-03-08T16:00:00.000Z"),
])
def test_local_effective_date_does_not_open_session(route, before, start):
    with pytest.raises(Rejected, match="NOT_EFFECTIVE"):
        read(route, dict(EXAMPLES[route], as_of=before))
    with pytest.raises(Rejected, match="SESSION_CLOSED"):
        read(route, dict(EXAMPLES[route], as_of=start))


@pytest.mark.parametrize("field,value,code", [
    ("environment", "LIVE", "SCOPE_INVALID"), ("account_id", "B", "SCOPE_INVALID"),
    ("trusted_source", False, "SOURCE_UNTRUSTED"), ("scope_matches", False, "AUTH_SCOPE_MISMATCH"),
    ("permitted", 1, "FORBIDDEN"), ("live_enabled", True, "CONFIG_UNSAFE"),
    ("allow_options", 0, "CONFIG_UNSAFE"), ("schema_version", "1.0.0", "VERSION_INVALID"),
])
def test_trusted_context_first(field, value, code):
    with pytest.raises(Rejected, match=code):
        read("US-P", None, replace(CONTEXT, **{field: value}))


def test_scope_version_and_route_before_terms():
    sample = dict(EXAMPLES["US-P"], binding={})
    for changes, code in [
        ({"environment": "PAPER"}, "SCOPE_INVALID"), ({"account_id": "B"}, "SCOPE_INVALID"),
        ({"schema_version": "1.0.0"}, "VERSION_INVALID"), ({"contract_id": "US-C"}, "ROUTE_MISMATCH")
    ]:
        with pytest.raises(Rejected, match=code):
            read("US-P", {**sample, **changes})
    for route in ("US-S", "HK-S"):
        with pytest.raises(Rejected, match="ROUTE_MISMATCH"):
            read(route, EXAMPLES[route])


def test_duplicate_nested_key_and_malformed_document():
    raw = json.dumps(EXAMPLES["HK-C"])
    duplicate = raw.replace('"right":', '"right":"PUT","right":')
    for doc in (duplicate, raw[:-1], None, "[]"):
        with pytest.raises(Rejected, match="SCHEMA_INVALID"):
            market.preview_market(doc, route="HK-C", context=CONTEXT)


def test_v1_still_rejects_put_and_market_snapshots():
    v1 = json.loads((FIXTURES / "chain.json").read_bytes())
    for sample in (dict(v1["templates"][0], right="PUT"), EXAMPLES["US-P"], EXAMPLES["HK-P"]):
        with pytest.raises(Rejected) as error:
            preview_option(sample, context=Context(**v1["context"]), as_of=v1["as_of"])
        assert "SCHEMA_INVALID" in error.value.reasons
