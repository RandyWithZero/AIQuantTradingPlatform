"""Read-only ADR 0003 option snapshots. No order or settlement interface."""

import json
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from jsonschema import Draft202012Validator

from .chain import Context, Rejected


_ROOT = Path(__file__).resolve().parents[2] / "contracts/market-v2"
_RULES_SHA = "bd72a3a792a459b1ae5465be61d453dba9f710107ca97ed48d58463bdc7e0b63"
# External test plan, independent of the submitted snapshot and its stage hashes.
_TRACES = {
    "US-C": "00000000-0000-4000-8000-000000000202",
    "US-P": "00000000-0000-4000-8000-000000000203",
    "HK-C": "00000000-0000-4000-8000-000000000205",
    "HK-P": "00000000-0000-4000-8000-000000000206",
}


@dataclass(frozen=True)
class Delivery:
    contract_id: str
    qty: int
    unit: str


@dataclass(frozen=True)
class Terms:
    underlying: str
    right: str
    strike_minor: int
    strike_unit: str
    series: str
    effective_date: str
    last_trade_at: str
    expires_at: str
    multiplier: int
    deliverable: Delivery


@dataclass(frozen=True)
class MarketPreview:
    contract_id: str
    trace_id: str
    market: str
    venue: str
    instrument_id: str
    calendar_id: str
    calendar_version: str
    zone: str
    as_of: str
    terms: Terms
    side: str
    qty: int
    qty_unit: str
    currency: str
    quote_unit: str
    tick_minor: int
    price_minor: int
    premium_total_minor: int
    deliverable_shares: int
    status: str = field(init=False, default="OPTIONS_DISABLED")


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


_VALIDATOR = Draft202012Validator(json.loads(
    (_ROOT / "snapshot.schema.json").read_text(encoding="utf-8"), object_pairs_hook=_unique
))


def _digest(obj):
    encoded = json.dumps(obj, sort_keys=True, separators=(",", ":"))
    return sha256(encoded.encode("ascii")).hexdigest()


def _load_rules():
    try:
        rules = json.loads((_ROOT / "rules.json").read_text(encoding="utf-8"),
                           object_pairs_hook=_unique)
        digest = _digest(rules)
    except (OSError, ValueError, RecursionError) as exc:
        raise Rejected("RULE_MISSING") from exc
    if digest != _RULES_SHA:
        raise Rejected("RULE_MISSING")
    return rules


def _check_context(context):
    if not isinstance(context, Context):
        raise Rejected("FORBIDDEN")
    if (context.environment, context.account_id) != ("SIMULATOR", "A"):
        raise Rejected("SCOPE_INVALID")
    if context.permitted is not True:
        raise Rejected("FORBIDDEN")
    if context.trusted_source is not True:
        raise Rejected("SOURCE_UNTRUSTED")
    if context.scope_matches is not True:
        raise Rejected("AUTH_SCOPE_MISMATCH")
    if context.live_enabled is not False or context.allow_options is not False:
        raise Rejected("CONFIG_UNSAFE")
    if context.schema_version != "2.0.0":
        raise Rejected("VERSION_INVALID")


def _positive(value):
    return type(value) is int and 1 <= value <= 999999999


def _check_terms(binding):
    if not isinstance(binding, dict):
        raise Rejected("SCHEMA_INVALID")
    terms = binding.get("terms")
    if not isinstance(terms, dict):
        terms = {}
    errors = []
    if not _positive(terms.get("multiplier")):
        errors.append("OPTION_MULTIPLIER_INVALID")
    item = terms.get("deliverable")
    if (not isinstance(item, dict) or set(item) != {"contract_id", "qty", "unit"}
            or item["contract_id"] not in ("US-S", "HK-S")
            or item["unit"] != "SHARE" or not _positive(item["qty"])):
        errors.append("OPTION_DELIVERABLE_INVALID")
    if errors:
        raise Rejected(*errors)


def _check_time(value, calendar, terms):
    try:
        local = datetime.fromisoformat(value).astimezone(ZoneInfo(calendar["zone"]))
    except (ValueError, OverflowError) as exc:
        raise Rejected("SCHEMA_INVALID") from exc
    except ZoneInfoNotFoundError as exc:
        raise Rejected("CALENDAR_UNKNOWN") from exc
    day = local.date().isoformat()
    if day < terms.effective_date:
        raise Rejected("NOT_EFFECTIVE")
    # All three instants have the schema's fixed UTC millisecond representation.
    if value >= terms.expires_at:
        raise Rejected("EXPIRED")
    if value >= terms.last_trade_at:
        raise Rejected("TRADING_ENDED")
    kind = calendar["days"].get(day)
    if kind is None:
        raise Rejected("CALENDAR_UNKNOWN")
    clock = local.strftime("%H:%M")
    if not any(start <= clock < end for start, end in calendar["sessions"][kind]):
        raise Rejected("SESSION_CLOSED")


def preview_market(raw: str, *, route: str, context: Context) -> MarketPreview:
    """Validate a single JSON document against an independently selected option route."""
    _check_context(context)
    if not isinstance(raw, str):
        raise Rejected("SCHEMA_INVALID")
    try:
        snapshot = json.loads(raw, object_pairs_hook=_unique)
    except (ValueError, RecursionError) as exc:
        raise Rejected("SCHEMA_INVALID") from exc
    if not isinstance(snapshot, dict):
        raise Rejected("SCHEMA_INVALID")
    if (snapshot.get("environment"), snapshot.get("account_id")) != ("SIMULATOR", "A"):
        raise Rejected("SCOPE_INVALID")
    if snapshot.get("schema_version") != context.schema_version:
        raise Rejected("VERSION_INVALID")
    if not isinstance(route, str) or route not in _TRACES or snapshot.get("contract_id") != route:
        raise Rejected("ROUTE_MISMATCH")

    rules = _load_rules()
    rule = rules["contracts"][route]
    binding = snapshot.get("binding")
    _check_terms(binding)
    if not _VALIDATOR.is_valid(snapshot):
        raise Rejected("SCHEMA_INVALID")
    # JSON Schema treats 1.0 as an integer. The wire contract requires integer tokens.
    if not all(_positive(snapshot[key]) for key in ("price_minor", "qty", "lots")):
        raise Rejected("SCHEMA_INVALID")
    if _digest(binding) != _digest(rule):
        raise Rejected("BINDING_MISMATCH")
    trace = _TRACES[route]
    reference = _digest(dict(schema_version=context.schema_version, environment=context.environment,
                             account_id=context.account_id, trace_id=trace, contract_id=route,
                             binding=rule))
    if snapshot["trace_id"] != trace or set(snapshot["stages"].values()) != {reference}:
        raise Rejected("TRACE_MISMATCH")

    price, qty = snapshot["price_minor"], snapshot["qty"]
    if price % rule["tick_minor"]:
        raise Rejected("TICK_INVALID")
    if qty % rule["qty_step"] or qty != snapshot["lots"] * rule["lot_size"]:
        raise Rejected("QUANTITY_INVALID")
    calendar = rules["calendars"][rule["calendar_id"]]
    terms = binding["terms"]
    terms = Terms(**{**terms, "deliverable": Delivery(**terms["deliverable"])})
    _check_time(snapshot["as_of"], calendar, terms)
    return MarketPreview(
        contract_id=route, trace_id=trace, market=rule["market"], venue=rule["venue"],
        instrument_id=rule["instrument_id"], calendar_id=rule["calendar_id"],
        calendar_version=rule["calendar_version"], zone=calendar["zone"],
        as_of=snapshot["as_of"], terms=terms, side=snapshot["side"],
        qty=qty, qty_unit=rule["qty_unit"], currency=rule["currency"],
        quote_unit=rule["quote_unit"], tick_minor=rule["tick_minor"], price_minor=price,
        premium_total_minor=qty * price * terms.multiplier,
        deliverable_shares=qty * terms.deliverable.qty,
    )
