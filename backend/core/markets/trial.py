"""Offline arithmetic for fixed synthetic option histories. No account or DB interface."""

from dataclasses import dataclass
from datetime import datetime

from backend.options.market import preview_market

from .samples import decode, encode, example, identifier, positive


@dataclass(frozen=True)
class Line:
    event_id: str
    kind: str
    remaining: int
    premium_minor: int
    strike_minor: int
    shares: int


@dataclass(frozen=True)
class Trial:
    route: str
    currency: str
    underlying: str
    lines: tuple[Line, ...]
    reason: str | None
    originals: tuple[bytes, ...]


def _line(contract, event, prior):
    kind, key, qty = event["kind"], event["event_id"], event["contracts"]
    at = event["at"]
    if not positive(qty) or not isinstance(at, str):
        raise ValueError("EVENT_INVALID")
    try:
        stamp = datetime.fromisoformat(at)
    except ValueError as exc:
        raise ValueError("EVENT_INVALID") from exc
    if not at.endswith("Z") or stamp.isoformat(timespec="milliseconds").replace("+00:00", "Z") != at:
        raise ValueError("EVENT_INVALID")
    terms = contract.terms
    long = contract.side == "BUY"
    if not prior:
        if kind != "PREMIUM" or qty != contract.qty or at != contract.as_of:
            raise ValueError("POSITION_MISSING")
        premium = qty * contract.price_minor * terms.multiplier
        return Line(key, kind, qty, -premium if long else premium, 0, 0)
    remaining = prior[-1].remaining
    if kind == "EXPIRY":
        if at < terms.expires_at or qty != remaining:
            raise ValueError("EXPIRY_INVALID")
        return Line(key, kind, 0, 0, 0, 0)
    if kind == "VOID":
        last = prior[-1]
        if (last.kind not in ("ASSIGNMENT", "EXERCISE") or event["reverses"] != last.event_id
                or qty != prior[-2].remaining - remaining):
            raise ValueError("REVERSAL_INVALID")
        return Line(key, kind, remaining + qty, 0, -last.strike_minor, -last.shares)
    if kind != ("EXERCISE" if long else "ASSIGNMENT") or qty > remaining or at >= terms.expires_at:
        raise ValueError("SETTLEMENT_INVALID")
    # Strike is per delivered share, independent of the premium multiplier.
    shares = qty * terms.deliverable.qty
    if long != (terms.right == "CALL"):
        shares = -shares
    return Line(key, kind, remaining - qty, 0, -shares * terms.strike_minor, shares)


def trial(route, snapshot: bytes, history: tuple[bytes, ...], *, context) -> Trial:
    """Only the trusted test plan supplies route, context and the static sample sequence."""
    contract = preview_market(snapshot.decode("utf-8"), route=route, context=context)
    if encode(decode(snapshot)) != encode(example(route)):
        raise ValueError("PLAN_MISMATCH")
    if type(history) is not tuple or not all(type(raw) is bytes for raw in history):
        raise ValueError("STATIC_HISTORY_REQUIRED")
    expected = dict(source="OFFLINE_SAMPLE", contract_id=route, trace_id=contract.trace_id,
                    currency=contract.currency, calendar_version=contract.calendar_version)
    fields = {"event_id", "at", "contracts", "kind"} | expected.keys()
    seen, lines = {}, []
    previous = contract.as_of
    reason = None
    try:
        for raw in history:
            event = decode(raw)
            key = event.get("event_id")
            if not identifier(key):
                raise ValueError("EVENT_INVALID")
            if key in seen:
                if seen[key] != raw:
                    raise ValueError("EVENT_CONFLICT")
                continue
            required = fields | {"reverses"} if event.get("kind") == "VOID" else fields
            if set(event) != required or any(event[k] != v for k, v in expected.items()):
                raise ValueError("BINDING_MISMATCH")
            line = _line(contract, event, lines)
            if event["at"] < previous:
                raise ValueError("OUT_OF_ORDER")
            previous = event["at"]
            seen[key] = raw
            lines.append(line)
        if not lines:
            raise ValueError("POSITION_MISSING")
    except ValueError as exc:
        reason = str(exc)
    return Trial(route, contract.currency, contract.terms.underlying, tuple(lines), reason, history)
