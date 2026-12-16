"""Pure SYNTH-CALL metadata previews. No order, pricing or settlement interface."""

import json
import random
import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker


_ROOT = Path(__file__).resolve().parents[2] / "contracts" / "v1"
_SCHEMA = json.loads((_ROOT / "option-preview.schema.json").read_text(encoding="utf-8"))
_POLICY = json.loads((_ROOT / "examples/policy.json").read_text(encoding="utf-8"))
_SPECIAL = {
    "multiplier": "OPTION_MULTIPLIER_INVALID",
    "deliverable": "OPTION_DELIVERABLE_INVALID",
}


def _validator(schema):
    return Draft202012Validator({"$defs": _SCHEMA["$defs"], **schema},
                                format_checker=FormatChecker())


# Partition v1 so diagnostic order never depends on schema traversal order.
_FIELDS = {name: _validator(_SCHEMA["properties"][name]) for name in _SPECIAL}
_OTHER = _validator({
    **_SCHEMA,
    "properties": {**_SCHEMA["properties"], "multiplier": {}, "deliverable": {}},
    "required": [key for key in _SCHEMA["required"] if key not in _SPECIAL],
})
_PRICE = _validator(_SCHEMA["$defs"]["Price"])


@dataclass(frozen=True)
class Context:
    """Trusted simulator inputs, separate from untrusted option metadata."""

    environment: str
    account_id: str
    permitted: bool
    trusted_source: bool
    scope_matches: bool
    schema_version: str
    live_enabled: bool
    allow_options: bool


class Rejected(ValueError):
    def __init__(self, *reasons):
        self.reasons = reasons
        super().__init__(", ".join(reasons))


def _check_context(context):
    if not isinstance(context, Context):
        raise Rejected("FORBIDDEN")
    for ok, code in (
        (context.environment == "SIMULATOR", "ENVIRONMENT_MISMATCH"),
        (context.account_id == "A", "ACCOUNT_MISMATCH"),
        (context.permitted is True, "FORBIDDEN"),
        (context.trusted_source is True, "SOURCE_UNTRUSTED"),
        (context.scope_matches is True, "AUTH_SCOPE_MISMATCH"),
        (context.live_enabled is context.allow_options is False, "CONFIG_UNSAFE"),
        (context.schema_version == "1.0.0", "VERSION_UNSUPPORTED"),
    ):
        if not ok:
            raise Rejected(code)


def _timestamp(value):
    if isinstance(value, str) and re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z", value
    ):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            pass
    raise Rejected("SCHEMA_INVALID")


def _cents(price):
    return int(price.replace(".", ""))


def _usd(cents):
    return f"{cents // 100}.{cents % 100:02d}"


@dataclass(frozen=True)
class Deliverable:
    instrument_id: str
    qty: str
    qty_unit: str


@dataclass(frozen=True)
class Instrument:
    security_type: str
    instrument_id: str
    underlying: str
    right: str
    strike: str
    expiry: str
    qty: str
    qty_unit: str
    premium: str
    currency: str
    multiplier: str
    deliverable: Deliverable


@dataclass(frozen=True)
class Preview:
    instrument: Instrument
    premium_total_usd: str
    deliverable_shares: int
    delivery_relation: str
    expiry_state: str

    status: str = field(init=False, default="OPTIONS_DISABLED")


def _preview(value, today):
    if not isinstance(value, dict):
        raise Rejected("SCHEMA_INVALID")
    reasons = [code for name, code in _SPECIAL.items()
               if name not in value or not _FIELDS[name].is_valid(value[name])]
    if not _OTHER.is_valid(value):
        reasons.append("SCHEMA_INVALID")
    if reasons:
        raise Rejected(*reasons)

    contracts = int(value["qty"])
    multiplier = int(value["multiplier"])
    shares = int(value["deliverable"]["qty"])
    expiry = value["expiry"]
    state = "EXPIRY_DATE"
    if today < expiry:
        state = "BEFORE_EXPIRY_DATE"
    elif today > expiry:
        state = "AFTER_EXPIRY_DATE"
    return Preview(
        instrument=Instrument(**{**value, "deliverable": Deliverable(**value["deliverable"])}),
        premium_total_usd=_usd(contracts * _cents(value["premium"]) * multiplier),
        deliverable_shares=contracts * shares,
        delivery_relation="DIFFERENT_COUNTS" if shares != multiplier else "EQUAL_COUNTS",
        expiry_state=state,
    )


def preview_option(value, *, context: Context, as_of: str) -> Preview:
    """Reject malformed metadata, otherwise return disabled, date-only observations."""
    _check_context(context)
    return _preview(value, _timestamp(as_of).date().isoformat())


def _spot(quote, now):
    if quote is None:
        raise Rejected("QUOTE_MISSING")
    if not isinstance(quote, dict) or set(quote) != {
        "instrument_id", "currency", "source", "price", "source_time", "delayed"
    }:
        raise Rejected("SCHEMA_INVALID")
    if quote["source"] != "synthetic":
        raise Rejected("SOURCE_UNTRUSTED")
    if (quote["instrument_id"] != "SYNTH" or quote["currency"] != "USD"
            or not _PRICE.is_valid(quote["price"])):
        raise Rejected("SCHEMA_INVALID")
    if quote["delayed"] is not False:
        raise Rejected("QUOTE_DELAYED")
    age = now - _timestamp(quote["source_time"])
    if age < timedelta(0):
        raise Rejected("QUOTE_FUTURE")
    if age >= timedelta(milliseconds=_POLICY["quote_max_age_ms_exclusive"]):
        raise Rejected("QUOTE_STALE")
    return _cents(quote["price"])


def build_chain(templates, quote, *, context: Context, as_of: str, seed: int) -> tuple[Preview, ...]:
    """Expand one validated strike per expiry into a synthetic three-strike grid.

    The seeded step is 1–5% of the supplied spot, truncated to whole cents
    (minimum one cent). Premium is a fixed unit-test input for all three rows.
    """
    _check_context(context)
    now = _timestamp(as_of)
    today = now.date().isoformat()
    if type(seed) is not int or not isinstance(templates, (list, tuple)):
        raise Rejected("SCHEMA_INVALID")
    if not templates:
        raise Rejected("MISSING_TEMPLATE")
    anchors = [_preview(value, today) for value in templates]
    if len({row.instrument.expiry for row in anchors}) != len(anchors):
        raise Rejected("DUPLICATE_EXPIRY")

    spot = _spot(quote, now)
    step = max(1, spot * random.Random(seed).randint(1, 5) // 100)
    rows = []
    for anchor in sorted(anchors, key=lambda row: row.instrument.expiry):
        strike = _cents(anchor.instrument.strike)
        # Only strike varies. Never truncate a grid on overflow.
        for price in (_usd(strike - step), anchor.instrument.strike, _usd(strike + step)):
            if not _PRICE.is_valid(price):
                raise Rejected("SCHEMA_INVALID")
            rows.append(replace(anchor, instrument=replace(anchor.instrument, strike=price)))
    return tuple(rows)
