"""Synthetic inbound options only. No broker, local execution engine or ledger."""

import json
from dataclasses import FrozenInstanceError, asdict, replace
from pathlib import Path

import pytest

from backend.options.broker_reports import convert_option
from backend.options.chain import Context, Rejected


ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = json.loads((ROOT / "contracts/market-v2/examples.json").read_bytes())
CONTEXT = Context(**json.loads((ROOT / "fixtures/synthetic/options/market.json").read_bytes())["context"])
SOURCES = ("IBKR", "TIGER")
# Currency, contracts, multiplier, shares per contract, premium in minor units, total shares.
CASES = {
    "US-C": ("USD", 1, 100, 100, 10000, 100),
    "US-P": ("USD", 3, 37, 75, 13875, 225),
    "HK-C": ("HKD", 2, 50, 50, 8000, 100),
    "HK-P": ("HKD", 3, 40, 60, 14400, 180),
}
M, D = "OPTION_MULTIPLIER_INVALID", "OPTION_DELIVERABLE_INVALID"


def sample(source, route):
    # Build the two wire layouts independently of the conversion table.
    row = EXAMPLES[route].copy()
    row["at"] = row.pop("as_of")
    binding, qty, price = row.pop("binding"), row.pop("qty"), row.pop("price_minor")
    if source == "IBKR":
        row.update(contract=binding, position=qty, priceMinor=price, action=row.pop("side"))
    else:
        row.update(instrument=binding, held_contracts=qty, price_minor=price)
    return dict(row, source=source, event_id="synthetic-1", live_enabled=False, allow_options=False)


def wire(data):
    return json.dumps(data).encode()


@pytest.mark.parametrize("route", CASES)
def test_same_number_separate_sources_and_stable_read(route):
    reports = []
    for source in SOURCES:
        raw = wire(sample(source, route))
        report = convert_option(source, raw, route=route, context=CONTEXT)
        assert report == convert_option(source, raw, route=route, context=CONTEXT)
        assert (report.source, report.account_id, report.event_id) == (source, "A", "synthetic-1")
        assert report.status == "OPTIONS_DISABLED"
        p = report.preview
        assert (p.contract_id, p.status, p.qty_unit, p.terms.deliverable.unit) == (
            route, "OPTIONS_DISABLED", "CONTRACT", "SHARE")
        assert (p.currency, p.qty, p.terms.multiplier, p.terms.deliverable.qty,
                p.premium_total_minor, p.deliverable_shares) == CASES[route]
        assert asdict(p.terms) == EXAMPLES[route]["binding"]["terms"]
        assert (p.as_of, p.side) == (EXAMPLES[route]["as_of"], EXAMPLES[route]["side"])
        with pytest.raises(FrozenInstanceError):
            p.terms.deliverable.qty = 1
        reports.append(report)
    assert reports[0] != reports[1] and reports[0].preview == reports[1].preview


@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("route", CASES)
@pytest.mark.parametrize("missing,reasons", [
    (("multiplier",), (M,)),
    (("deliverable",), (D,)),
    (("deliverable", "multiplier"), (M, D)),
    (("deliverable.qty",), (D,)),
    (("deliverable.contract_id",), (D,)),
    (("deliverable.unit",), (D,)),
    (("expires_at",), ("SCHEMA_INVALID",)),
    (("underlying",), ("SCHEMA_INVALID",)),
    (("strike_minor",), ("SCHEMA_INVALID",)),
    (("right",), ("SCHEMA_INVALID",)),
])
def test_missing_terms_never_filled_from_route(source, route, missing, reasons):
    data = json.loads(wire(sample(source, route)))
    terms = data["contract" if source == "IBKR" else "instrument"]["terms"]
    for path in missing:
        if path.startswith("deliverable."):
            del terms["deliverable"][path.split(".")[1]]
        else:
            del terms[path]
    with pytest.raises(Rejected) as error:
        convert_option(source, wire(data), route=route, context=CONTEXT)
    assert error.value.reasons == reasons


@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("route", ["US-P", "HK-P"])
def test_strict_units_scope_and_layout(source, route):
    payload = sample(source, route)
    binding = "contract" if source == "IBKR" else "instrument"
    quantity = "position" if source == "IBKR" else "held_contracts"

    def reject(raw, code, **overrides):
        args = dict(source=source, route=route, context=CONTEXT)
        with pytest.raises(Rejected) as error:
            convert_option(raw=raw, **(args | overrides))
        assert error.value.reasons[0] == code

    raw = wire(payload)
    reject(raw, "SOURCE_UNTRUSTED", source="TIGER" if source == "IBKR" else "IBKR")
    reject(raw, "ROUTE_MISMATCH", route=route[:2] + "-S")
    reject(raw, "CONFIG_UNSAFE", context=replace(CONTEXT, allow_options=True))
    reject(raw, "CONFIG_UNSAFE", context=replace(CONTEXT, live_enabled=True))
    for flag in ("live_enabled", "allow_options"):
        reject(wire({k: v for k, v in payload.items() if k != flag}), "CONFIG_UNSAFE")
        reject(wire({**payload, flag: 0}), "CONFIG_UNSAFE")
    reject(wire(dict(payload, account_id="B")), "SCOPE_INVALID")
    reject(raw.replace(b'"multiplier":', b'"multiplier": 100, "multiplier":'), "SCHEMA_INVALID")
    reject(wire(dict(payload, qty=3)), "SCHEMA_INVALID")
    price = "priceMinor" if source == "IBKR" else "price_minor"
    for key in (quantity, price, binding, "event_id", "stages", "at"):
        reject(wire({k: v for k, v in payload.items() if k != key}), "SCHEMA_INVALID")
    for invalid in (True, 3.0, "3", 0):
        reject(wire({**payload, quantity: invalid}), "SCHEMA_INVALID")
    for field, value in (("currency", "HKD" if route == "US-P" else "USD"), ("qty_unit", "SHARE")):
        changed = json.loads(raw)
        del changed[binding][field]
        reject(wire(changed), "SCHEMA_INVALID")
        changed[binding][field] = value
        reject(wire(changed), "BINDING_MISMATCH")
    for invalid in (True, 0, -1):
        changed = json.loads(raw)
        changed[binding]["terms"]["multiplier"] = invalid
        reject(wire(changed), M)
    changed = json.loads(raw)
    terms = changed[binding]["terms"]
    terms["deliverable"]["qty"] = terms["multiplier"]
    reject(wire(changed), "BINDING_MISMATCH")
    terms["deliverable"]["unit"] = "CONTRACT"
    reject(wire(changed), D)
