"""Read-only synthetic market-v2 quotes. No v1 adaptation or execution path."""

import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from jsonschema import Draft202012Validator

from .outbox import SCOPE, digest

_ROOT = Path(__file__).resolve().parents[2] / "contracts/market-v2"
_RULES_SHA256 = "bd72a3a792a459b1ae5465be61d453dba9f710107ca97ed48d58463bdc7e0b63"
# Trusted synthetic plan from ADR 0003, independent of incoming evidence.
_TRACES = {
    "US-S": "00000000-0000-4000-8000-000000000201",
    "US-C": "00000000-0000-4000-8000-000000000202",
    "US-P": "00000000-0000-4000-8000-000000000203",
    "HK-S": "00000000-0000-4000-8000-000000000204",
    "HK-C": "00000000-0000-4000-8000-000000000205",
    "HK-P": "00000000-0000-4000-8000-000000000206",
}
_FIELDS = {"snapshot", "snapshot_id", "received_at", "available_at", "license",
           "adjustment_version", "delayed", "bid_minor", "ask_minor"}


@dataclass(frozen=True)
class MarketQuote:
    contract_id: str
    snapshot_id: str
    as_of: str
    received_at: str
    available_at: str
    calendar_version: str
    currency: str
    quote_unit: str
    bid_minor: int
    ask_minor: int
    contract_status: str
    raw: bytes


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("SCHEMA_INVALID")
    return obj


def _invalid_number(token):
    raise ValueError("SCHEMA_INVALID")


def _decode(raw, *, index_only=False):
    if type(raw) is not bytes:
        raise ValueError("SCHEMA_INVALID")
    try:
        # A fractional price in a later revision must not invalidate an earlier read.
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique,
                         parse_float=float if index_only else _invalid_number,
                         parse_constant=_invalid_number)
    except (ValueError, RecursionError) as exc:
        raise ValueError("SCHEMA_INVALID") from exc
    if not isinstance(obj, dict):
        raise ValueError("SCHEMA_INVALID")
    return obj


_SCHEMA = Draft202012Validator(_decode((_ROOT / "snapshot.schema.json").read_bytes()))


def _rules():
    try:
        rules = _decode((_ROOT / "rules.json").read_bytes())
        if digest(rules) == _RULES_SHA256:
            return rules
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError("RULE_MISSING") from exc
    raise ValueError("RULE_MISSING")


def _instant(value):
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ValueError("CLOCK_UNTRUSTED")
    try:
        instant = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("CLOCK_UNTRUSTED") from exc
    if instant.isoformat(timespec="milliseconds").replace("+00:00", "Z") != value:
        raise ValueError("CLOCK_UNTRUSTED")
    return instant


def _session(instant, calendar, terms):
    try:
        local = instant.astimezone(ZoneInfo(calendar["zone"]))
    except (OverflowError, ZoneInfoNotFoundError) as exc:
        raise ValueError("CALENDAR_UNKNOWN") from exc
    day = local.date().isoformat()
    if terms and day < terms["effective_date"]:
        raise ValueError("NOT_EFFECTIVE")
    kind = calendar["days"].get(day)
    if kind is None:
        raise ValueError("CALENDAR_UNKNOWN")
    clock = local.strftime("%H:%M")
    for start, end in calendar["sessions"][kind]:
        if start <= clock < end:
            return day, start
    raise ValueError("SESSION_CLOSED")


def _positive(value):
    return type(value) is int and 1 <= value <= 999_999_999


def _check_snapshot(snapshot, route, rule):
    if (snapshot.get("environment"), snapshot.get("account_id")) != SCOPE:
        raise ValueError("SCOPE_INVALID")
    if snapshot.get("schema_version") != "2.0.0":
        raise ValueError("VERSION_INVALID")
    if snapshot.get("contract_id") != route:
        raise ValueError("ROUTE_MISMATCH")
    binding = snapshot.get("binding")
    if not isinstance(binding, dict):
        raise ValueError("SCHEMA_INVALID")
    if "terms" in rule:
        terms = binding.get("terms")
        if not isinstance(terms, dict) or not _positive(terms.get("multiplier")):
            raise ValueError("OPTION_MULTIPLIER_INVALID")
        item = terms.get("deliverable")
        if (not isinstance(item, dict) or set(item) != {"contract_id", "qty", "unit"}
                or not _positive(item["qty"]) or item["unit"] != "SHARE"
                or item["contract_id"] not in ("US-S", "HK-S")):
            raise ValueError("OPTION_DELIVERABLE_INVALID")
    if not _SCHEMA.is_valid(snapshot) or not all(
        _positive(snapshot[k]) for k in ("price_minor", "qty", "lots")
    ):
        raise ValueError("SCHEMA_INVALID")
    if digest(binding) != digest(rule):
        raise ValueError("BINDING_MISMATCH")
    reference = digest(dict(schema_version="2.0.0", environment=SCOPE[0], account_id=SCOPE[1],
                            contract_id=route, trace_id=_TRACES[route], binding=rule))
    if snapshot["trace_id"] != _TRACES[route] or set(snapshot["stages"].values()) != {reference}:
        raise ValueError("TRACE_MISMATCH")
    if snapshot["price_minor"] % rule["tick_minor"]:
        raise ValueError("TICK_INVALID")
    if snapshot["qty"] % rule["qty_step"] or snapshot["qty"] != snapshot["lots"] * rule["lot_size"]:
        raise ValueError("QUANTITY_INVALID")


def _rank(quote, now):
    snapshot = quote.get("snapshot")
    if not isinstance(snapshot, dict):
        raise ValueError("SNAPSHOT_MISSING")
    source = _instant(snapshot.get("as_of"))
    received = _instant(quote.get("received_at"))
    available = _instant(quote.get("available_at"))
    if max(source, received, available) > now:
        return None
    if not source <= received <= available:
        raise ValueError("CLOCK_UNTRUSTED")
    return source, available


def screen(route: str, at: str, raw: bytes | None) -> MarketQuote:
    """Check one UTF-8 JSON observation against a trusted route and decision clock."""
    now = _instant(at)
    if raw is None:
        raise ValueError("SNAPSHOT_MISSING")
    if type(route) is not str or route not in _TRACES:
        raise ValueError("ROUTE_MISMATCH")
    quote = _decode(raw)
    rank = _rank(quote, now)
    if rank is None:
        raise ValueError("QUOTE_FUTURE")
    source, _ = rank
    rules = _rules()
    rule = rules["contracts"][route]
    _check_snapshot(quote["snapshot"], route, rule)
    if not isinstance(quote.get("snapshot_id"), str) or not quote["snapshot_id"].strip():
        raise ValueError("SNAPSHOT_MISSING")
    if quote.get("license") != "SYNTHETIC_ONLY":
        raise ValueError("ENTITLEMENT_MISSING")
    adjustment = quote.get("adjustment_version")
    if adjustment != "raw-v1" and not (adjustment == "split-2-for-1-v1" and "terms" not in rule):
        raise ValueError("ADJUSTMENT_UNKNOWN")
    if type(quote.get("delayed")) is not bool:
        raise ValueError("SCHEMA_INVALID")
    if quote["delayed"]:
        raise ValueError("QUOTE_DELAYED")
    bid, ask = quote.get("bid_minor"), quote.get("ask_minor")
    if bid is None or ask is None:
        raise ValueError("SNAPSHOT_MISSING")
    if set(quote) != _FIELDS or not _positive(bid) or not _positive(ask):
        raise ValueError("SCHEMA_INVALID")
    if bid % rule["tick_minor"] or ask % rule["tick_minor"]:
        raise ValueError("TICK_INVALID")
    if bid > ask:
        raise ValueError("QUOTE_CROSSED")
    calendar = rules["calendars"][rule["calendar_id"]]
    terms = rule.get("terms")
    # _rank guarantees source <= now. The decision clock therefore bounds both
    # timestamps, and expiry takes precedence over an earlier trading cutoff.
    if terms:
        if now >= _instant(terms["expires_at"]):
            raise ValueError("EXPIRED")
        if now >= _instant(terms["last_trade_at"]):
            raise ValueError("TRADING_ENDED")
    if _session(source, calendar, terms) != _session(now, calendar, terms):
        raise ValueError("SESSION_CLOSED")
    if now - source >= timedelta(milliseconds=5000):
        raise ValueError("QUOTE_STALE")
    status = "OPTIONS_DISABLED" if terms else "CONTRACT_VALID"
    return MarketQuote(
        contract_id=route, snapshot_id=quote["snapshot_id"], as_of=quote["snapshot"]["as_of"],
        received_at=quote["received_at"], available_at=quote["available_at"],
        calendar_version=rule["calendar_version"], currency=rule["currency"],
        quote_unit=rule["quote_unit"], bid_minor=bid, ask_minor=ask, contract_status=status, raw=raw,
    )


def visible(route: str, at: str, history: Iterable[bytes]) -> MarketQuote:
    """Select by knowledge time before screening. Never fall back from a bad winner."""
    now = _instant(at)
    if type(route) is not str or route not in _TRACES:
        raise ValueError("ROUTE_MISMATCH")
    newest = None
    winners = []
    seen = {}
    for raw in history:
        quote = _decode(raw, index_only=True)
        snapshot = quote.get("snapshot")
        if not isinstance(snapshot, dict):
            raise ValueError("SNAPSHOT_MISSING")
        if snapshot.get("contract_id") != route:
            continue
        rank = _rank(quote, now)
        if rank is None:
            continue
        key = quote.get("snapshot_id")
        if not isinstance(key, str) or not key.strip():
            raise ValueError("SNAPSHOT_MISSING")
        if key in seen:
            if seen[key] != raw:
                raise ValueError("SNAPSHOT_CONFLICT")
            continue
        seen[key] = raw
        if newest is None or rank > newest:
            newest, winners = rank, [raw]
        elif rank == newest:
            winners.append(raw)
    if not winners:
        raise ValueError("SNAPSHOT_MISSING")
    if len(winners) != 1:
        raise ValueError("SNAPSHOT_AMBIGUOUS")
    return screen(route, at, winners[0])
