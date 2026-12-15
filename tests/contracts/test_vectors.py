"""Offline contract vectors. No service, risk approval or broker is exercised."""
import hashlib
import json
from copy import deepcopy
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker


ROOT = Path(__file__).resolve().parents[2] / "contracts" / "v1"


def read(name):
    return json.loads((ROOT / (name + ".json")).read_text(encoding="utf-8"))


def validator(name):
    schema = read(name + ".schema")
    Draft202012Validator.check_schema(schema)
    formats = FormatChecker()

    @formats.checks("date-time", raises=ValueError)
    def valid_calendar(value):
        if isinstance(value, str):
            datetime.fromisoformat(value)
        return True

    return Draft202012Validator(schema, format_checker=formats)


EVENT = validator("events")
PREVIEW = validator("option-preview")
CHAIN = read("examples/chain")
POLICY = read("examples/policy")
OPTION = read("examples/option-preview")


def digest(obj):
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("ascii")
    return hashlib.sha256(raw).hexdigest()


def intent_hash(event):
    payload = event["payload"].copy()
    payload.pop("intent_hash")
    return digest(dict(environment=event["environment"], account_id=event["account_id"],
                       payload=payload))


@pytest.mark.parametrize("event", CHAIN + [read("examples/" + name)
                                           for name in ("denied", "rejected", "correction")])
def test_examples(event):
    EVENT.validate(event)
    assert datetime.fromisoformat(event["occurred_at"]) <= datetime.fromisoformat(event["recorded_at"])
    for key in ("as_of", "evaluated_at", "expires_at"):
        if key in event["payload"]:
            datetime.fromisoformat(event["payload"][key])


@pytest.mark.parametrize("event", CHAIN)
@pytest.mark.parametrize("field,value", [
    ("environment", "PAPER"), ("environment", "LIVE"), ("account_id", "B"),
    ("schema_version", "2.0.0"), ("schema_version", "1.1.0"), ("trace_id", ""),
    ("occurred_at", "2026-02-30T14:30:00.000Z"),
    ("recorded_at", "2026-01-05T14:30:00.000+01:00"), ("source_timezone", "local"),
    ("occurred_at", "2026-01-05T14:30:00.000Z\n"), ("live_enabled", True),
])
def test_closed_envelope(event, field, value):
    assert not EVENT.is_valid({**event, field: value})


@pytest.mark.parametrize("base,field,value", [
    (0, "target_qty", "1.2"), (0, "as_of", "yesterday"), (1, "qty", 10),
    (1, "qty", "10.0"), (1, "qty", "010"), (1, "qty", "0"), (1, "qty", "-1"),
    (1, "qty", "1000000000"), (1, "qty_unit", "CONTRACT"), (1, "currency", "HKD"),
    (1, "limit_price", "10.001"), (1, "limit_price", "0.00"), (1, "limit_price", 10.0),
    (1, "side", "SELL"), (1, "security_type", "OPTION"), (1, "research", "enable live"),
    (2, "allowed", False), (2, "reason_codes", ["AUTH_EXPIRED"]), (2, "reserved_amount", "0.00"),
    (3, "qty_delta", "4"), (3, "status", "REJECTED"), (4, "source", "LIVE"),
    (4, "qty_cumulative", "10"), (4, "qty_delta", "0"), (4, "execution_id", ""),
    (4, "fee", "1.00"), (4, "price", "1e1"), (4, "currency", "EUR"),
])
def test_bad_payload(base, field, value):
    event = deepcopy(CHAIN[base])
    event["payload"][field] = value
    assert not EVENT.is_valid(event)


@pytest.mark.parametrize("event", CHAIN + [read("examples/denied")])
def test_required_fields(event):
    for section in (None, "payload"):
        for key in (event if section is None else event[section]):
            candidate = deepcopy(event)
            del (candidate if section is None else candidate[section])[key]
            assert not EVENT.is_valid(candidate), key


def test_binding_and_exact_settlement():
    signal, intent, decision, ack, *fills = CHAIN
    assert len({e["event_id"] for e in CHAIN}) == len(CHAIN)
    for field in ("trace_id", "correlation_id", "environment", "account_id"):
        assert len({e[field] for e in CHAIN}) == 1
    assert signal["causation_id"] is None
    assert intent["causation_id"] == signal["event_id"]
    assert decision["causation_id"] == intent["event_id"]
    s, order, risk = (e["payload"] for e in CHAIN[:3])
    assert all(s[k] == order[k] for k in s.keys() & order.keys())
    assert digest(read("examples/quote")) == s["source_data_hash"]
    assert s["as_of"] <= risk["evaluated_at"] < risk["expires_at"] <= order["expires_at"]
    assert intent_hash(intent) == order["intent_hash"] == risk["intent_hash"]
    assert risk["intent_id"] == order["intent_id"]
    assert digest(POLICY) == risk["policy_hash"]
    assert POLICY["allow_options"] is POLICY["live_enabled"] is False
    assert risk["allowed"] and risk["max_qty"] == order["qty"] == s["target_qty"]
    assert risk["max_notional"] == risk["reserved_amount"]
    limit = Decimal(order["limit_price"])
    reserved = Decimal(risk["reserved_amount"])
    assert reserved == Decimal(order["qty"]) * limit
    cash, position = Decimal("1000.00"), 0
    for event in [ack, *fills]:
        assert event["causation_id"] == decision["event_id"]
        report = event["payload"]
        assert report["client_order_ref"] == report["intent_id"] == order["intent_id"]
        if report["event_kind"] == "FILL":
            qty = int(report["qty_delta"])
            assert Decimal(report["price"]) <= limit
            cash -= qty * Decimal(report["price"]) + Decimal(report["fee"])
            position += qty
            reserved -= qty * limit
            if position == 4:
                assert (cash, reserved) == (Decimal("960.00"), Decimal("60.00"))
    assert (cash, position, reserved) == (Decimal("900.00"), 10, 0)


def test_intent_identity():
    event = deepcopy(CHAIN[1])
    event["trace_id"] = CHAIN[0]["event_id"]
    event["recorded_at"] = "2026-01-05T14:30:01.000Z"
    assert intent_hash(event) == CHAIN[1]["payload"]["intent_hash"]
    for key, value in (("qty", "11"), ("strategy_version", "demo-v2"), ("limit_price", "9.99")):
        changed = deepcopy(event)
        changed["payload"][key] = value
        assert intent_hash(changed) != intent_hash(event)


@pytest.mark.parametrize("missing", [("multiplier",), ("deliverable",), ("deliverable", "multiplier")])
def test_option_required(missing):
    PREVIEW.validate(OPTION)
    assert not PREVIEW.is_valid({k: v for k, v in OPTION.items() if k not in missing})


@pytest.mark.parametrize("field,value", [
    ("multiplier", "0"), ("multiplier", "-1"), ("multiplier", "1.25"),
    ("expiry", "2026-02-30"), ("deliverable", {}), ("deliverable", {"cash": "25.00"}),
    ("deliverable", {**OPTION["deliverable"], "qty": "0"}),
])
def test_invalid_metadata(field, value):
    assert not PREVIEW.is_valid({**OPTION, field: value})


@pytest.mark.parametrize("shares", ["100", "75"])
def test_parse_never_grants_permission(shares):
    option = deepcopy(OPTION)
    option["deliverable"]["qty"] = shares
    PREVIEW.validate(option)
    assert not POLICY["allow_options"]
    assert not EVENT.is_valid({**CHAIN[1], "payload": {**CHAIN[1]["payload"], **option}})


@pytest.mark.parametrize("age,expected", [(-1, False), (4999, True), (5000, False), (5001, False)])
def test_synthetic_freshness(age, expected):
    now = datetime.fromisoformat(CHAIN[2]["occurred_at"])
    quote_time = now - timedelta(milliseconds=age)
    assert (timedelta() <= now - quote_time <
            timedelta(milliseconds=POLICY["quote_max_age_ms_exclusive"])) is expected


@pytest.mark.parametrize("remaining,expected", [(1, True), (0, False), (-1, False)])
def test_expiry(remaining, expected):
    expiry = datetime.fromisoformat(CHAIN[2]["payload"]["expires_at"])
    now = expiry - timedelta(milliseconds=remaining)
    assert (now < expiry) is expected


def authorization_matches(intent, grant, now):
    """Reference predicate for an existing synthetic grant, independent of new risk checks."""
    order = intent["payload"]
    return (
        intent["environment"] == grant["environment"] == POLICY["environment"]
        and intent["account_id"] == grant["account_id"] == POLICY["account_id"]
        and grant["intent_id"] == order["intent_id"]
        and grant["intent_hash"] == intent_hash(intent) == order["intent_hash"]
        and grant["policy_hash"] == digest(POLICY)
        and now < min(grant["expires_at"], order["expires_at"])
    )


@pytest.mark.parametrize("field,invalid", [
    ("environment", "PAPER"), ("account_id", "B"), ("policy_hash", "f" * 64),
    ("intent_id", CHAIN[0]["event_id"]), ("intent_hash", "0" * 64),
    ("expires_at", CHAIN[2]["occurred_at"]),
])
def test_scoped_grant(field, invalid):
    intent, decision = CHAIN[1:3]
    grant = {k: decision[k] for k in ("environment", "account_id")}
    for key in ("intent_id", "intent_hash", "policy_hash", "expires_at"):
        grant[key] = decision["payload"][key]
    now = decision["occurred_at"]
    assert authorization_matches(intent, grant, now)
    grant[field] = invalid
    assert not authorization_matches(intent, grant, now)
