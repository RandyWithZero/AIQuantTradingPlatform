"""Static evidence for the two independent option rows of the simulator matrix."""

import json
import sqlite3
import sys
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from backend.options import lifecycle
from backend.options.chain import Context, Rejected
from backend.options.lifecycle.stress import terminal_stress
from backend.options.market import preview_market


ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "fixtures/synthetic"
HISTORIES = FIXTURES / "option-lifecycle"
CONTEXT = Context(**json.loads((FIXTURES / "options/market.json").read_bytes())["context"])
POSITIONS = json.loads((ROOT / "contracts/market-v2/examples.json").read_bytes())
EXPECTED = json.loads((HISTORIES / "expected.json").read_bytes())
ROUTES = ("US-C", "US-P", "HK-C", "HK-P")
PUTS = ("US-P", "HK-P")


def history(route):
    return json.loads((HISTORIES / f"{route}.json").read_bytes())


def read(route, data, position=None, context=CONTEXT):
    raw = json.dumps(POSITIONS[route] if position is None else position)
    return lifecycle.replay(raw, json.dumps(data), route=route, context=context)


def reject(code, route, *args, **kwargs):
    with pytest.raises(Rejected) as caught:
        read(route, *args, **kwargs)
    actual = caught.value.reasons[0]
    print("REJECT", route, code, actual)
    assert actual == code


@pytest.fixture(autouse=True)
def offline(request):
    """Observe synchronous backend calls during both positive and negative reads."""
    other = []

    def trace(frame, event, arg):
        if event == "call":
            name = frame.f_globals.get("__name__", "")
            if name.startswith("backend.") and not name.startswith("backend.options."):
                other.append((name, frame.f_code.co_name))

    previous = sys.getprofile()
    sys.setprofile(trace)
    try:
        yield
    finally:
        sys.setprofile(previous)
    print("OTHER_BACKEND_CALLS", request.node.name, len(other))
    assert not other


@pytest.mark.parametrize("route", ROUTES)
def test_history(route):
    data = history(route)
    result = read(route, data)
    assert read(route, data) == read(route, data) == result
    assert result.version == "option-history-1"
    assert result.source == "STATIC_SYNTHETIC"
    assert result.status == "OPTIONS_DISABLED" and not result.duplicates
    assert result.contract_id == route and result.underlying == route[:2] + "-S"
    assert result.calendar_version == route[:2].lower() + "-opt-2"
    assert result.currency == route[:2] + "D"
    assert result.position_sha256 == data["position_sha256"]
    for row, event, expected in zip(result.rows, data["events"], EXPECTED[route], strict=True):
        assert (row.event_id, row.kind, row.at, row.qty, row.target) == (
            event["id"], event["kind"], event["at"], event["qty"], event.get("target"))
        actual = [asdict(row)[key] for key in EXPECTED["columns"]]
        print("ROW", row.event_id, result.calendar_version, result.currency, expected, actual)
        assert actual == expected
    end = result.rows[-1]
    for spot, expected in EXPECTED["stress"][route]:
        pnl = end.cash_minor - data["initial_cash_minor"] + spot * end.shares
        print("STRESS", route, spot, expected, pnl)
        assert pnl == expected


@pytest.mark.parametrize("route", ROUTES)
def test_late_duplicates_and_conflict(route):
    data = history(route)
    events = data["events"]
    reference = read(route, data)
    events[2:2] = [events[1]]
    events.extend([events[4], events[4]])
    duplicate = read(route, data)
    assert duplicate.rows == reference.rows
    assert duplicate.duplicates == (route + "/2", route + "/4", route + "/4")
    events[-1] = {**events[-1], "qty": True}
    with pytest.raises(lifecycle.Conflict) as error:
        read(route, data)
    assert error.value.reasons == ("EVENT_CONFLICT",)
    assert json.loads(error.value.original) == history(route)["events"][3]
    assert json.loads(error.value.incoming)["qty"] is True
    assert read(route, history(route)) == reference


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("field,value,code", [
    ("version", "2.0.0", "VERSION_INVALID"),
    ("source", "OTHER", "SOURCE_UNTRUSTED"),
    ("contract_id", "US-S", "BINDING_MISMATCH"),
    ("currency", "XXX", "BINDING_MISMATCH"),
    ("calendar_version", "us-eq-2", "BINDING_MISMATCH"),
    ("settlement", "CASH", "TERMS_UNKNOWN"),
    ("exercise_style", None, "TERMS_UNKNOWN"),
    ("position_sha256", "0" * 64, "POSITION_MISMATCH"),
    ("initial_cash_minor", True, "RESOURCES_UNKNOWN"),
    ("initial_shares", 1, "PLAN_MISMATCH"),
    ("order", {}, "SCHEMA_INVALID"),
    ("events", [], "POSITION_MISSING"),
])
def test_header(route, field, value, code):
    data = history(route)
    if value is None:
        del data[field]
    else:
        data[field] = value
    reject(code, route, data)


@pytest.mark.parametrize("route", ROUTES)
def test_reject_wrong_position(route):
    data = history(route)
    other = ("HK" if route.startswith("US") else "US") + route[2:]
    reject("ROUTE_MISMATCH", route, data, POSITIONS[other])
    reject("BINDING_MISMATCH", route, history(other))
    with pytest.raises(Rejected, match="POSITION_MISSING"):
        lifecycle.replay(None, json.dumps(data), route=route, context=CONTEXT)
    sample = deepcopy(POSITIONS[route])
    sample["price_minor"] *= 2
    reject("POSITION_MISMATCH", route, data, sample)
    del sample["price_minor"]
    reject("SCHEMA_INVALID", route, data, sample)
    for field, code in [("deliverable", "OPTION_DELIVERABLE_INVALID"),
                        ("multiplier", "OPTION_MULTIPLIER_INVALID")]:
        sample = deepcopy(POSITIONS[route])
        del sample["binding"]["terms"][field]
        reject(code, route, data, sample)
    for key in ("live_enabled", "allow_options"):
        reject("CONFIG_UNSAFE", route, data, context=replace(CONTEXT, **{key: True}))
    reject("SCOPE_INVALID", route, data, context=replace(CONTEXT, account_id="B"))
    reject("SOURCE_UNTRUSTED", route, data, context=replace(CONTEXT, trusted_source=False))


@pytest.mark.parametrize("route", ROUTES)
def test_reject_duplicate_keys(route):
    raw = json.dumps(POSITIONS[route])
    data = json.dumps(history(route))
    for invalid in (data.replace('"qty":', '"qty":1,"qty":', 1),
                    '{"events": [],' + data[1:]):
        with pytest.raises(Rejected, match="DUPLICATE_KEY"):
            lifecycle.replay(raw, invalid, route=route, context=CONTEXT)


@pytest.mark.parametrize("route", PUTS)
@pytest.mark.parametrize("index,patch,code", [
    (0, {"qty": 0}, "POSITION_MISMATCH"),
    (0, {"kind": "ASSIGNMENT"}, "POSITION_MISSING"),
    (1, {"at": "2026-02-29T01:00:00.000Z"}, "TIME_INVALID"),
    (1, {"at": "2026-03-09T00:00:00.000Z"}, "TIME_REVERSED"),
    (1, {"at": "2026-03-09T05:05:00+00:00"}, "TIME_INVALID"),
    (2, {"target": "OTHER/2"}, "TARGET_INVALID"),
    (2, {"kind": "PENDING", "target": None}, "EVENT_INVALID"),
    (3, {"qty": 4}, "QUANTITY_INVALID"),
    (3, {"qty": 1.0}, "EVENT_INVALID"),
    (3, {"qty": False}, "EVENT_INVALID"),
    (3, {"kind": "EXERCISE"}, "SIDE_INVALID"),
    (3, {"kind": "TRADE"}, "EVENT_INVALID"),
    (3, {"task": {}}, "EVENT_INVALID"),
    (3, {"id": "OTHER/4"}, "SEQUENCE_INVALID"),
    (4, {"target": "OTHER/4"}, "TARGET_INVALID"),
    (4, {"qty": 1}, "TARGET_INVALID"),
    (5, {"kind": "REVERSE", "target": "OTHER/4"}, "TARGET_INVALID"),
    (6, {"kind": "EXPIRY"}, "EXPIRY_INVALID"),
    (7, {"kind": "OBSERVE"}, "OBSERVATION_INVALID"),
    (7, {"kind": "LAPSE", "qty": 2}, "LAPSE_INVALID"),
    (8, {"qty": 1}, "LAPSE_INVALID"),
    (8, {"kind": "ASSIGNMENT"}, "EXPIRED"),
])
def test_bad_event(route, index, patch, code):
    data = history(route)
    data["events"][index].update(patch)
    reject(code, route, data)


@pytest.mark.parametrize("route", PUTS)
def test_missing_page_and_terminal(route):
    data = history(route)
    data["events"].pop()
    reject("HISTORY_INCOMPLETE", route, data)
    data["events"].pop(3)
    reject("SEQUENCE_INVALID", route, data)


@pytest.mark.parametrize("route,cash", [
    ("US-C", 109999), ("HK-C", 207999), ("US-P", 166124), ("HK-P", 201599)
])
def test_short_by_one_minor_unit(route, cash):
    reject("CASH_SHORTFALL", route, {**history(route), "initial_cash_minor": cash})


@pytest.mark.parametrize("route,midnight,half_close,cutoff", [
    ("US-P", "2026-03-09T04:00:00.000Z", "2026-03-10T16:55:00.000Z", "19:45"),
    ("HK-P", "2026-03-08T16:00:00.000Z", "2026-03-10T03:55:00.000Z", "07:30"),
])
def test_local_boundaries(route, midnight, half_close, cutoff):
    data = history(route)
    zero = datetime.fromisoformat(midnight)
    for ms, code in [(-1, "NOT_EFFECTIVE"), (0, "SESSION_CLOSED"), (1, "SESSION_CLOSED")]:
        at = (zero + timedelta(milliseconds=ms)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        reject(code, route, data, {**POSITIONS[route], "as_of": at})
    for at, code in [(half_close, "SESSION_CLOSED"),
                     ("2026-03-20T" + cutoff + ":00.000Z", "TRADING_ENDED")]:
        changed = history(route)
        changed["events"][3]["at"] = at
        reject(code, route, changed)
    expiry = POSITIONS[route]["binding"]["terms"]["expires_at"]
    for event, ms in zip(data["events"][-3:], (-1, 0, 1), strict=True):
        assert datetime.fromisoformat(event["at"]) == (
            datetime.fromisoformat(expiry) + timedelta(milliseconds=ms))
    data["events"][7]["at"] = data["events"][8]["at"]
    reject("EXPIRY_INVALID", route, data)


@pytest.mark.parametrize("route", ROUTES)
def test_counterfactual_units_only_in_arithmetic(route):
    p = preview_market(json.dumps(POSITIONS[route]), route=route, context=CONTEXT)
    terms = p.terms
    delivery = terms.deliverable
    larger = replace(p, terms=replace(terms, multiplier=terms.multiplier + 1))
    extra = replace(p, terms=replace(terms, deliverable=replace(delivery, qty=delivery.qty + 1)))
    assert lifecycle._delivery(larger, p.qty) == lifecycle._delivery(p, p.qty)
    assert abs(lifecycle._premium(larger) - lifecycle._premium(p)) == p.qty * p.price_minor
    assert lifecycle._premium(extra) == lifecycle._premium(p)
    assert lifecycle._delivery(extra, p.qty)[1] - lifecycle._delivery(p, p.qty)[1] == p.qty
    # Neither altered term is valid under the frozen market-v2 route.
    for changed in (larger, extra):
        sample = deepcopy(POSITIONS[route])
        sample["binding"]["terms"] = asdict(changed.terms)
        reject("BINDING_MISMATCH", route, history(route), sample)


@pytest.mark.parametrize("route,at,code", [
    ("HK-P", "2026-03-10T04:00:00.000Z", "SESSION_CLOSED"),
    ("HK-P", "2026-03-11T02:00:00.000Z", "SESSION_CLOSED"),
    ("US-P", "2026-03-11T14:00:00.000Z", "SESSION_CLOSED"),
    ("HK-P", "2026-03-12T02:00:00.000Z", "CALENDAR_UNKNOWN"),
    ("US-P", "2026-03-12T14:00:00.000Z", "CALENDAR_UNKNOWN"),
])
def test_closed_or_unknown_session(route, at, code):
    data = history(route)
    data["events"][3]["at"] = at
    reject(code, route, data)


def test_hk_lunch_on_full_day():
    data = history("HK-P")
    data["events"][3]["at"] = "2026-03-20T04:00:00.000Z"
    reject("SESSION_CLOSED", "HK-P", data)


@pytest.mark.parametrize("route", ROUTES)
def test_cannot_substitute_another_valid_early_event(route):
    data = history(route)
    data["events"][3]["at"] = data["events"][3]["at"].replace(".000Z", ".001Z")
    reject("PLAN_MISMATCH", route, data)


@pytest.mark.parametrize("route,currency,contracts,multiplier,per_contract,net", [
    ("US-C", "USD", 1, 100, 100, 100),
    ("US-P", "USD", 3, 37, 75, 75),
    ("HK-C", "HKD", 2, 50, 50, 100),
    ("HK-P", "HKD", 3, 40, 60, 60),
])
def test_terminal_stress(route, currency, contracts, multiplier, per_contract, net, monkeypatch):
    # The offline fixture also rejects calls to other backend modules.
    def no_database(*args, **kwargs):
        pytest.fail("terminal stress opened a database")

    monkeypatch.setattr(sqlite3, "connect", no_database)
    result = terminal_stress(route=route, context=CONTEXT)
    assert result == terminal_stress(route=route, context=CONTEXT)
    # Only descriptive fields may leave the module. No submission payload.
    assert asdict(result) == {
        "contract_id": route, "currency": currency, "status": "OPTIONS_DISABLED",
        "contracts": contracts, "multiplier": multiplier,
        "shares_per_contract": per_contract, "net_shares": net,
        "points": tuple({"spot_minor": spot, "pnl_minor": pnl}
                        for spot, pnl in EXPECTED["stress"][route]),
    }
    for key in ("live_enabled", "allow_options"):
        with pytest.raises(Rejected) as caught:
            terminal_stress(route=route, context=replace(CONTEXT, **{key: True}))
        assert caught.value.reasons == ("CONFIG_UNSAFE",)

    read = Path.read_bytes

    def missing_history(path):
        if path == HISTORIES / f"{route}.json":
            raise FileNotFoundError(path)
        return read(path)

    monkeypatch.setattr(Path, "read_bytes", missing_history)
    with pytest.raises(Rejected, match="ORIGINAL_MISSING"):
        terminal_stress(route=route, context=CONTEXT)
