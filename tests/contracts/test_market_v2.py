"""Offline, read-only market projections. No v1 adapter or transaction capability."""
import hashlib
import json
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from jsonschema import Draft202012Validator


ROOT = Path(__file__).resolve().parents[2] / "contracts" / "market-v2"


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def read(name):
    return json.loads((ROOT / name).read_text(encoding="utf-8"), object_pairs_hook=unique)


SCHEMA = read("snapshot.schema.json")
Draft202012Validator.check_schema(SCHEMA)
VALIDATOR = Draft202012Validator(SCHEMA)
RULES = read("rules.json")
RULES_SHA256 = "bd72a3a792a459b1ae5465be61d453dba9f710107ca97ed48d58463bdc7e0b63"
EXAMPLES = read("examples.json")
VECTORS = read("vectors.json")

# Independent input from the test driver, never selected by the incoming snapshot.
ROUTES = {
    "US-S": "00000000-0000-4000-8000-000000000201",
    "US-C": "00000000-0000-4000-8000-000000000202",
    "US-P": "00000000-0000-4000-8000-000000000203",
    "HK-S": "00000000-0000-4000-8000-000000000204",
    "HK-C": "00000000-0000-4000-8000-000000000205",
    "HK-P": "00000000-0000-4000-8000-000000000206",
}


def digest(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("ascii")).hexdigest()


def binding_hash(route, rule):
    return digest(dict(schema_version="2.0.0", environment="SIMULATOR", account_id="A",
                       trace_id=ROUTES[route], contract_id=route, binding=rule))


def positive(value):
    return type(value) is int and 1 <= value <= 999999999


def option_error(binding):
    terms = binding.get("terms")
    if not isinstance(terms, dict) or not positive(terms.get("multiplier")):
        return "OPTION_MULTIPLIER_INVALID"
    item = terms.get("deliverable")
    if (not isinstance(item, dict) or set(item) != {"contract_id", "qty", "unit"}
            or not positive(item["qty"]) or item["unit"] != "SHARE"
            or item["contract_id"] not in ("US-S", "HK-S")):
        return "OPTION_DELIVERABLE_INVALID"


def time_error(value, calendar, terms):
    try:
        instant = datetime.fromisoformat(value)
        local = instant.astimezone(ZoneInfo(calendar["zone"]))
    except (ValueError, OverflowError):
        return "SCHEMA_INVALID"
    day = local.date().isoformat()
    if terms:
        if day < terms["effective_date"]:
            return "NOT_EFFECTIVE"
        if value >= terms["expires_at"]:
            return "EXPIRED"
        if value >= terms["last_trade_at"]:
            return "TRADING_ENDED"
    kind = calendar["days"].get(day)
    windows = calendar["sessions"].get(kind)
    if windows is None:
        return "CALENDAR_UNKNOWN"
    clock = local.strftime("%H:%M")
    if not any(start <= clock < end for start, end in windows):
        return "SESSION_CLOSED"


def check(snapshot, route, rules):
    """First diagnostic only. CONTRACT_VALID and OPTIONS_DISABLED grant nothing."""
    if not isinstance(snapshot, dict):
        return "SCHEMA_INVALID"
    if (snapshot.get("environment"), snapshot.get("account_id")) != ("SIMULATOR", "A"):
        return "SCOPE_INVALID"
    if snapshot.get("schema_version") != "2.0.0":
        return "VERSION_INVALID"
    if route not in ROUTES or snapshot.get("contract_id") != route:
        return "ROUTE_MISMATCH"
    # Pin the whole release, including windows and underlying instruments.
    if digest(rules) != RULES_SHA256:
        return "RULE_MISSING"
    rule = rules["contracts"][route]
    calendar = rules["calendars"][rule["calendar_id"]]
    binding = snapshot.get("binding")
    if not isinstance(binding, dict):
        return "SCHEMA_INVALID"
    if rule["security_type"] == "OPTION":
        error = option_error(binding)
        if error:
            return error
    # JSON Schema also accepts numbers such as 1.0 as integers. Reject those tokens.
    if not VALIDATOR.is_valid(snapshot):
        return "SCHEMA_INVALID"
    if not all(positive(snapshot[key]) for key in ("price_minor", "qty", "lots")):
        return "SCHEMA_INVALID"
    if digest(binding) != digest(rule):
        return "BINDING_MISMATCH"
    if (snapshot["trace_id"] != ROUTES[route]
            or set(snapshot["stages"].values()) != {binding_hash(route, rule)}):
        return "TRACE_MISMATCH"
    if snapshot["price_minor"] % rule["tick_minor"]:
        return "TICK_INVALID"
    if snapshot["qty"] % rule["qty_step"] or snapshot["qty"] != snapshot["lots"] * rule["lot_size"]:
        return "QUANTITY_INVALID"
    error = time_error(snapshot["as_of"], calendar, rule.get("terms"))
    return error or ("OPTIONS_DISABLED" if "terms" in rule else "CONTRACT_VALID")


def patch(obj, path, value):
    *parents, key = path.split(".")
    for parent in parents:
        obj = obj[parent]
    assert key in obj, path
    if value is None:
        del obj[key]
    else:
        obj[key] = value


@pytest.mark.parametrize("case", VECTORS, ids=lambda case: case["id"])
def test_market_vector(case):
    route = case["route"]
    sample = deepcopy(EXAMPLES[case.get("source", route)])
    rules = deepcopy(RULES)
    if "omit" in case:
        patch(rules, case["omit"], None)
    for path, value in case["patch"].items():
        patch(sample, path, value)
    original = deepcopy(sample)
    for _ in range(3):
        result = check(sample, route, rules)
        assert result == case["expect"]
        assert sample == original
    print("VECTOR", case["id"], case["expect"], result)


def test_coverage():
    assert RULES["version"] == "2.0.0" and digest(RULES) == RULES_SHA256
    assert set(ROUTES) == set(EXAMPLES) == set(RULES["contracts"])
    assert len(VECTORS) == len({case["id"] for case in VECTORS})
    for route in ROUTES:
        rule = RULES["contracts"][route]
        calendar = RULES["calendars"][rule["calendar_id"]]
        assert calendar["version"] == rule["calendar_version"]
        assert calendar["dst"] == (rule["market"] == "US")
        if "terms" in rule:
            terms = rule["terms"]
            stock = RULES["contracts"][terms["underlying"]]
            assert stock["security_type"] == "STOCK" and stock["market"] == rule["market"]
            assert stock["calendar_id"] != rule["calendar_id"]
            assert terms["deliverable"]["contract_id"] == terms["underlying"]
            assert terms["last_trade_at"] < terms["expires_at"]
        names = {case["id"] for case in VECTORS if case["route"] == route}
        for suffix in ("open", "wrong-route", "missing-calendar", "wrong-market", "unit",
                       "unknown-version", "half-close", "closed", "bad-price", "bad-qty"):
            assert route + "-" + suffix in names


@pytest.mark.parametrize("route", ROUTES)
def test_closed_projection(route):
    sample = EXAMPLES[route]
    for section in ((), ("binding",), ("stages",), ("binding", "terms"),
                    ("binding", "terms", "deliverable")):
        if "terms" in section and "terms" not in sample["binding"]:
            continue
        original = sample
        for field in section:
            original = original[field]
        for key in original:
            candidate = deepcopy(sample)
            path = ".".join((*section, key))
            patch(candidate, path, None)
            assert check(candidate, route, RULES) not in ("CONTRACT_VALID", "OPTIONS_DISABLED"), path
    for stage in sample["stages"]:
        changed = {**sample["stages"], stage: "0" * 64}
        assert check({**sample, "stages": changed}, route, RULES) == "TRACE_MISMATCH"
    for key, value in (("live_enabled", True), ("allow_options", True), ("allowed", True),
                       ("authorization_id", "x"), ("qty", True), ("price_minor", 100.0),
                       ("as_of", "2026-02-30T13:35:00.000Z"), ("as_of", "2026-03-09")):
        assert check({**sample, key: value}, route, RULES) == "SCHEMA_INVALID"
    for other in ROUTES:
        if route == other:
            continue
        assert check(EXAMPLES[other], route, RULES) == "ROUTE_MISMATCH"
        assert check({**sample, "trace_id": ROUTES[other]}, route, RULES) == "TRACE_MISMATCH"
        rebound = {**EXAMPLES[other], "contract_id": route, "trace_id": ROUTES[route]}
        assert check(rebound, route, RULES) not in ("CONTRACT_VALID", "OPTIONS_DISABLED")
    for key, value in (("account_id", "B"), ("environment", "PAPER"), ("environment", "LIVE")):
        assert check({**sample, key: value, "binding": {}}, route, RULES) == "SCOPE_INVALID"
    assert check({**sample, "schema_version": "1.0.0", "binding": {}}, route, RULES) == "VERSION_INVALID"


@pytest.mark.parametrize("route,minor,shares", [
    ("US-C", 10000, 100), ("US-P", 13875, 225),
    ("HK-C", 8000, 100), ("HK-P", 14400, 180),
])
def test_option_units(route, minor, shares):
    sample = EXAMPLES[route]
    assert check(sample, route, RULES) == "OPTIONS_DISABLED"
    terms = sample["binding"]["terms"]
    assert sample["qty"] * sample["price_minor"] * terms["multiplier"] == minor
    assert sample["qty"] * terms["deliverable"]["qty"] == shares


def test_v1_and_market_snapshots_are_disjoint():
    for schema, example in (("events", "chain"), ("option-preview", "option-preview")):
        old = Draft202012Validator(read(f"../v1/{schema}.schema.json"))
        sample = read(f"../v1/examples/{example}.json")
        for obj in sample if isinstance(sample, list) else [sample]:
            assert old.is_valid(obj) and not VALIDATOR.is_valid(obj)
        assert not any(old.is_valid(obj) for obj in EXAMPLES.values())
    with pytest.raises(ValueError, match="duplicate key"):
        json.loads('{"market":"US","market":"HK"}', object_pairs_hook=unique)
