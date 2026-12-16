"""Pure replay of the four static option histories. No execution or persistence."""

import json
import re
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256

from ..chain import Context, Rejected
from ..market import MarketPreview, preview_market


# Canonical histories after deduplication. Each pins the complete position,
# including fields not covered by the market-v2 stage references.
_PLANS = {
    "US-C": "ed4c35e65a2538e10261a0415e622e4224d700c9983c8ccca97e8c79748b2ff7",
    "US-P": "a4dd47df1b00204350b966bdd63d00e8ccc60e98b9d3362fb772588c94e7b64f",
    "HK-C": "051fc1c7bef4d7a25eb2d4b138009f7aec0f7d9bebe4eb9eb0c2e304e21c81de",
    "HK-P": "87cc2448b30049e3636ee12ad098432df9d46d2d6926a310297037f071121e80",
}
_HEADER = {
    "version", "source", "contract_id", "position_sha256", "calendar_version",
    "currency", "exercise_style", "settlement", "initial_cash_minor",
    "initial_shares", "events",
}


class Conflict(Rejected):
    """Keep both canonical records. The caller retains the original input text."""

    def __init__(self, original, incoming):
        super().__init__("EVENT_CONFLICT")
        self.original = original
        self.incoming = incoming


@dataclass(frozen=True)
class Row:
    event_id: str
    kind: str
    at: str
    qty: int
    target: str | None
    cash_delta_minor: int
    shares_delta: int
    remaining: int
    cash_minor: int
    shares: int


@dataclass(frozen=True)
class History:
    version: str
    source: str
    contract_id: str
    calendar_version: str
    currency: str
    underlying: str
    position_sha256: str
    rows: tuple[Row, ...]
    duplicates: tuple[str, ...]
    status: str = "OPTIONS_DISABLED"


def _require(valid, code):
    if not valid:
        raise Rejected(code)


def _unique(pairs):
    values = dict(pairs)
    _require(len(values) == len(pairs), "DUPLICATE_KEY")
    return values


def _document(raw):
    _require(type(raw) is str, "SCHEMA_INVALID")
    try:
        value = json.loads(raw, object_pairs_hook=_unique)
    except Rejected:
        raise
    except (ValueError, RecursionError) as exc:
        raise Rejected("SCHEMA_INVALID") from exc
    _require(type(value) is dict, "SCHEMA_INVALID")
    return value


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _digest(value):
    return sha256(_canonical(value).encode("ascii")).hexdigest()


def _check_header(data, position, p):
    _require(data.get("version") == "option-history-1", "VERSION_INVALID")
    _require(data.get("source") == "STATIC_SYNTHETIC", "SOURCE_UNTRUSTED")
    _require(data.get("contract_id") == p.contract_id
             and data.get("calendar_version") == p.calendar_version
             and data.get("currency") == p.currency, "BINDING_MISMATCH")
    _require(data.get("position_sha256") == _digest(position), "POSITION_MISMATCH")
    _require(data.get("exercise_style") == "EXPLICIT_ONLY"
             and data.get("settlement") == "SHARES_AT_STRIKE", "TERMS_UNKNOWN")
    _require(set(data) == _HEADER and type(data["events"]) is list, "SCHEMA_INVALID")
    for key in ("initial_cash_minor", "initial_shares"):
        _require(type(data[key]) is int and data[key] >= 0, "RESOURCES_UNKNOWN")


def _distinct(events, route):
    originals, unique, duplicates = {}, [], []
    for event in events:
        _require(type(event) is dict and type(event.get("id")) is str, "EVENT_INVALID")
        key = event["id"]
        payload = _canonical(event)
        if key in originals:
            if originals[key] != payload:
                raise Conflict(originals[key], payload)
            duplicates.append(key)
            continue
        _require(key == f"{route}/{len(unique) + 1}", "SEQUENCE_INVALID")
        originals[key] = payload
        unique.append(event)
    return unique, tuple(duplicates)


def _check_event(event, previous):
    keys = {"id", "at", "kind", "qty"}
    if event.get("kind") in ("CANCEL", "REVERSE"):
        keys.add("target")
        _require(type(event.get("target")) is str, "TARGET_INVALID")
    _require(set(event) == keys and type(event["kind"]) is str
             and type(event["qty"]) is int and event["qty"] >= 0, "EVENT_INVALID")
    at = event["at"]
    _require(type(at) is str and re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z", at
    ), "TIME_INVALID")
    try:
        datetime.fromisoformat(at)
    except ValueError as exc:
        raise Rejected("TIME_INVALID") from exc
    _require(at >= previous, "TIME_REVERSED")


def _premium(p: MarketPreview):
    sign = -1 if p.side == "BUY" else 1
    return sign * p.qty * p.price_minor * p.terms.multiplier


def _delivery(p: MarketPreview, qty: int):
    sign = 1 if (p.side == "BUY") == (p.terms.right == "CALL") else -1
    shares = sign * qty * p.terms.deliverable.qty
    return -shares * p.terms.strike_minor, shares


def _project(events, data, position, p, context):
    rows = []
    cash, shares = data["initial_cash_minor"], data["initial_shares"]
    remaining = 0
    expired = False
    expiry = p.terms.expires_at
    _require(events and events[0].get("kind") == "POSITION", "POSITION_MISSING")
    for event in events:
        last = rows[-1] if rows else None
        _check_event(event, last.at if last else p.as_of)
        kind, at, qty = event["kind"], event["at"], event["qty"]
        target = event.get("target")
        dc = ds = 0
        if last and last.kind == "PENDING":
            _require(kind == "CANCEL", "PENDING_UNRESOLVED")
        if kind == "POSITION":
            _require(not rows and at == p.as_of and qty == p.qty, "POSITION_MISMATCH")
            remaining = qty
            dc = _premium(p)
        elif kind == "OBSERVE":
            _require(at < expiry and qty == 0, "OBSERVATION_INVALID")
        elif kind == "EXPIRY":
            _require(not expired and at == expiry and qty == 0, "EXPIRY_INVALID")
            expired = True
        elif kind == "LAPSE":
            _require(expired and at >= expiry and qty == remaining > 0, "LAPSE_INVALID")
            remaining = 0
        else:
            # Only early notices use trading sessions. Expiry and observation
            # are separate clock facts, even after the last tradable instant.
            preview_market(json.dumps({**position, "as_of": at}),
                           route=p.contract_id, context=context)
            if kind in ("CANCEL", "REVERSE"):
                allowed = ("PENDING",) if kind == "CANCEL" else ("ASSIGNMENT", "EXERCISE")
                _require(last.kind in allowed and last.event_id == target
                         and last.qty == qty, "TARGET_INVALID")
                if kind == "REVERSE":
                    dc, ds = -last.cash_delta_minor, -last.shares_delta
                    remaining += qty
            elif kind in ("PENDING", "EXERCISE", "ASSIGNMENT"):
                _require(0 < qty <= remaining, "QUANTITY_INVALID")
                if kind != "PENDING":
                    _require((kind == "EXERCISE") == (p.side == "BUY"), "SIDE_INVALID")
                    dc, ds = _delivery(p, qty)
                    remaining -= qty
            else:
                raise Rejected("EVENT_INVALID")
        cash += dc
        shares += ds
        _require(cash >= 0, "CASH_SHORTFALL")
        _require(shares >= 0, "SHARE_SHORTFALL")
        rows.append(Row(event["id"], kind, at, qty, target, dc, ds, remaining, cash, shares))
    _require(remaining == 0, "HISTORY_INCOMPLETE")
    return tuple(rows)


def replay(position_raw: str, history_raw: str, *, route: str, context: Context) -> History:
    """Return a complete disabled projection or raise Rejected. Never publish a prefix."""
    _require(position_raw is not None, "POSITION_MISSING")
    p = preview_market(position_raw, route=route, context=context)
    position = _document(position_raw)
    data = _document(history_raw)
    _check_header(data, position, p)
    events, duplicates = _distinct(data["events"], route)
    rows = _project(events, data, position, p, context)
    _require(_digest({**data, "events": events}) == _PLANS[route], "PLAN_MISMATCH")
    return History(data["version"], data["source"], route, p.calendar_version,
                   p.currency, p.terms.underlying, data["position_sha256"], rows, duplicates)
