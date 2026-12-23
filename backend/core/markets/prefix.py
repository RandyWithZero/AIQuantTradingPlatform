"""Read-only arithmetic on Relay's committed prefix of the four #13 histories."""

from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path

from backend.data.outbox import digest
from backend.oms.offline import restore
from backend.options.lifecycle.index import read_index

from .samples import decode, encode, example


_ROOT = Path(__file__).resolve().parents[3]
_INDEX = "48abc2c4835b24650cbc429d3af2ef45e3b87bdc857f7372775fd24b5d11c2a3"


@dataclass(frozen=True)
class Prefix:
    route: str
    currency: str
    pages: tuple[bytes, ...]
    rows: tuple[dict, ...]
    complete: bool


def _project(position, history, count):
    terms = position["binding"]["terms"]
    long = position["side"] == "BUY"
    cash, shares = history["initial_cash_minor"], history["initial_shares"]
    remaining = 0
    rows = []
    for event in history["events"][:count]:
        kind, qty = event["kind"], event["qty"]
        money = delivery = 0
        if kind == "POSITION":
            remaining = qty
            premium = qty * position["price_minor"] * terms["multiplier"]
            money = -premium if long else premium
        elif kind in ("EXERCISE", "ASSIGNMENT"):
            remaining -= qty
            delivery = qty * terms["deliverable"]["qty"]
            if long != (terms["right"] == "CALL"):
                delivery = -delivery
            money = -delivery * terms["strike_minor"]
        elif kind in ("REVERSE", "CANCEL"):
            previous = rows[-1]
            if previous["event_id"] != event["target"] or previous["qty"] != qty:
                raise ValueError("TARGET_INVALID")
            if kind == "REVERSE":
                remaining += qty
                money, delivery = -previous["cash_delta_minor"], -previous["shares_delta"]
        elif kind == "LAPSE":
            remaining -= qty
        elif kind not in ("OBSERVE", "EXPIRY", "PENDING"):
            raise ValueError("EVENT_INVALID")
        cash += money
        shares += delivery
        if min(cash, shares, remaining) < 0:
            raise ValueError("SHORTFALL")
        rows.append(dict(event_id=event["id"], kind=kind, at=event["at"], qty=qty,
                         target=event.get("target"), cash_delta_minor=money, shares_delta=delivery,
                         remaining=remaining, cash_minor=cash, shares=shares))
    return tuple(rows)


def trial_prefix(path, route, context, *, previous=()):
    """Read exact pages, never publish beyond the last independently confirmed ordinal."""
    index = read_index(route=route, context=context)
    raw = (_ROOT / "contracts/simulator-handoff/history-index.json").read_bytes()
    if sha256(raw).hexdigest() != _INDEX:
        raise ValueError("INDEX_CHANGED")
    record = decode(raw)[route]
    history_raw = (_ROOT / record["path"]).read_bytes()
    history = decode(history_raw)
    position = example(route)
    if (index.index_raw != encode(record) or index.history_raw != history_raw
            or sha256(history_raw).hexdigest() != record["file_sha256"]
            or digest(history) != record["plan_sha256"]
            or history["position_sha256"] != digest(position)
            or history["contract_id"] != route or history["version"] != "option-history-1"):
        raise ValueError("ORIGINAL_MISMATCH")
    pages = restore(path, route, context)
    if pages[:len(previous)] != previous or pages != index.pages[:len(pages)]:
        raise ValueError("PREFIX_CHANGED")
    rows = _project(position, history, len(pages))
    for ordinal, (page, row) in enumerate(zip(pages, rows, strict=True), 1):
        data = decode(page)
        if (data["ordinal"] != ordinal or data["pointer"] != f"/events/{ordinal-1}"
                or data["event"] != history["events"][ordinal-1]
                or data["route"] != route or data["file_sha256"] != record["file_sha256"]
                or data["plan_sha256"] != record["plan_sha256"]
                or data["position_sha256"] != history["position_sha256"]
                or encode(row) != encode(asdict(index.projection.rows[ordinal-1]))):
            raise ValueError("PROJECTION_MISMATCH")
    return Prefix(route, history["currency"], pages, rows, len(rows) == len(history["events"]))
