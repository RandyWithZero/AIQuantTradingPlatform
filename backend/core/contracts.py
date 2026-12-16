"""Strict v1 inputs for one already accepted, mapped simulator order."""

import json
import re
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

SCOPE = ("SIMULATOR", "A")
SOURCE = "LOCAL_SIM"
SCHEMA = Path(__file__).resolve().parents[2] / "contracts/v1/events.schema.json"
formats = FormatChecker()


@formats.checks("date-time", raises=ValueError)
def _calendar(value):
    if isinstance(value, str):
        datetime.fromisoformat(value)
    return True


_validator = Draft202012Validator(json.loads(SCHEMA.read_bytes()), format_checker=formats)


def digest(value) -> str:
    return sha256(json.dumps(value, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("SCHEMA_INVALID")
    return obj


def decode(raw: bytes, kind: str) -> dict:
    try:
        event = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise ValueError("SCHEMA_INVALID") from None
    if not isinstance(event, dict) or event.get("event_type") != kind:
        raise ValueError("SCHEMA_INVALID")
    if event.get("environment") != SCOPE[0]:
        raise ValueError("ENVIRONMENT_MISMATCH")
    if event.get("account_id") != SCOPE[1]:
        raise ValueError("ACCOUNT_MISMATCH")
    payload = event.get("payload")
    if not isinstance(payload, dict):
        raise ValueError("SCHEMA_INVALID")
    if kind == "ExecutionReport" and payload.get("source") != SOURCE:
        raise ValueError("SOURCE_UNTRUSTED")
    if event.get("schema_version") != "1.0.0":
        raise ValueError("VERSION_UNSUPPORTED")
    if payload.get("qty_unit", "SHARE") != "SHARE":
        raise ValueError("UNIT_INVALID")
    if payload.get("currency", "USD") != "USD":
        raise ValueError("CURRENCY_MISMATCH")
    if not _validator.is_valid(event) or event["occurred_at"] > event["recorded_at"]:
        raise ValueError("SCHEMA_INVALID")
    return event


def cents(value: str) -> int:
    if not isinstance(value, str) or not re.fullmatch(r"(0|[1-9][0-9]{0,17})\.[0-9]{2}", value):
        raise ValueError("INVALID_AMOUNT")
    return int(value.replace(".", ""))


def amount(value: int) -> str:
    return f"{value // 100}.{value % 100:02}"


@dataclass(frozen=True)
class Acceptance:
    """Trusted local adapter input, independent of the untrusted event stream."""

    scope: tuple[str, str]
    source: str
    attempt_id: str
    consumed_by: str
    epoch: int
    mapped_ref: str
    intent_hash: str
    decision_hash: str
    authorization_id: str
    reservation_id: str
    reserved_amount: str


@dataclass(frozen=True)
class Order:
    acceptance: Acceptance
    correlation_id: str
    decision_event: str
    intent_event: str
    signal_event: str
    accepted_after: str
    policy_hash: str
    strategy_version: str
    quantity: int
    limit: int

    @classmethod
    def bind(cls, intent: bytes, decision: bytes, accepted: Acceptance):
        original = decode(intent, "OrderIntent")
        grant = decode(decision, "RiskDecision")
        order, risk = original["payload"], grant["payload"]
        payload = order.copy()
        claimed_hash = payload.pop("intent_hash")
        actual_hash = digest(dict(environment=SCOPE[0], account_id=SCOPE[1], payload=payload))
        qty, limit = int(order["qty"]), cents(order["limit_price"])
        if not (
            accepted.scope == SCOPE and accepted.source == SOURCE
            and type(accepted.epoch) is int and accepted.epoch > 0
            and isinstance(accepted.attempt_id, str) and accepted.attempt_id.strip()
            and accepted.attempt_id == accepted.consumed_by
            and risk["allowed"] is True and digest(grant) == accepted.decision_hash
            and grant["causation_id"] == original["event_id"]
            and len({original["causation_id"], original["event_id"], grant["event_id"]}) == 3
            and grant["correlation_id"] == original["correlation_id"]
            and original["occurred_at"] <= risk["evaluated_at"] <= grant["occurred_at"]
            < risk["expires_at"] <= order["expires_at"]
            and order["intent_id"] == risk["intent_id"] == accepted.mapped_ref
            and actual_hash == claimed_hash == risk["intent_hash"] == accepted.intent_hash
            and risk["reservation_id"] == accepted.reservation_id
            and risk["authorization_id"] == accepted.authorization_id
            and risk["max_qty"] == order["qty"]
            and risk["reserved_amount"] == risk["max_notional"] == accepted.reserved_amount
            and cents(accepted.reserved_amount) == qty * limit
        ):
            raise ValueError("REFERENCE_MISMATCH")
        return cls(accepted, grant["correlation_id"], grant["event_id"], original["event_id"],
                   original["causation_id"], grant["occurred_at"], risk["policy_hash"], order["strategy_version"], qty, limit)

    def report(self, raw: bytes) -> dict:
        event = decode(raw, "ExecutionReport")
        payload = event["payload"]
        if not (
            payload["intent_id"] == payload["client_order_ref"] == self.acceptance.mapped_ref
            and event["causation_id"] == self.decision_event
            and event["event_id"] not in (self.signal_event, self.intent_event, self.decision_event)
            and event["correlation_id"] == self.correlation_id
            and event["occurred_at"] >= self.accepted_after
        ):
            raise ValueError("REFERENCE_MISMATCH")
        return event
