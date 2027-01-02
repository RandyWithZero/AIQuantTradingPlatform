"""Local synthetic packets only. No demo runtime or account connection."""
from dataclasses import replace
from pathlib import Path

import pytest

from backend.core.markets.samples import decode, encode
from backend.personal import broker_view
from backend.personal.broker_reports import (
    Execution, OriginalStockOrder, StockReport, StockReports, convert_stock,
)
from backend.simulator.markets.evidence import Config


def original_order(source, route, side="BUY"):
    # Local plan chosen before reading the wire. No values come from the report.
    order, venue, instrument, currency, shares, lots, limit = {
        "US-S": ("O-US", "SIM-US-EQ", "SYNTH", "USD", 10, 10, 1000),
        "HK-S": ("O-HK", "SIM-HK-EQ", "HK_SYNTH", "HKD", 200, 2, 2000),
    }[route]
    return OriginalStockOrder(
        source=source, config=Config("SIMULATOR", "A", False, False, route),
        order_id=order, venue=venue, instrument_id=instrument, currency=currency,
        side=side, shares=shares, lots=lots, limit_minor=limit,
    )


def packet(source, route):
    path = Path(__file__).with_name("fixtures") / f"{source.lower()}_stocks.json"
    return decode(path.read_bytes())[route]


@pytest.mark.parametrize("route,instrument,currency,qty,price,fee", [
    ("US-S", "SYNTH", "USD", 10, 1000, 125),
    ("HK-S", "HK_SYNTH", "HKD", 200, 2000, 230),
])
def test_same_numbers_independent_sources(route, instrument, currency, qty, price, fee):
    reports = StockReports()
    for source in ("IBKR", "TIGER"):
        original = original_order(source, route)
        value = packet(source, route)
        raw = encode(value)
        expected = StockReport(
            source, "A", route, instrument, currency, value["at"], f"O-{route[:2]}",
            "BUY", "FILLED", qty, qty, Execution(f"E-{route[:2]}", qty, price, fee), "SHARE",
        )
        assert reports.receive(source, raw, original=original) == expected
        assert reports.receive(source, raw, original=original) is None


@pytest.mark.parametrize("source,position_field", [("IBKR", "position"), ("TIGER", "held_shares")])
@pytest.mark.parametrize("route,filled,held", [("US-S", 10, 17), ("HK-S", 200, 300)])
def test_position_includes_prior_shares(source, position_field, route, filled, held):
    original = original_order(source, route)
    value = packet(source, route)
    value[position_field] = held
    report = StockReports().receive(source, encode(value), original=original)

    assert report.qty_unit == "SHARE"
    assert report.qty == filled
    assert report.execution is not None
    assert report.execution.qty == filled
    assert report.position_qty == held
    if source == "TIGER" and route == "HK-S":
        assert value["lots"] * 100 == report.execution.qty


@pytest.mark.parametrize("source", ["IBKR", "TIGER"])
@pytest.mark.parametrize("route,tick", [("US-S", 1), ("HK-S", 5)])
@pytest.mark.parametrize("side,improvement", [("BUY", -1), ("SELL", 1)])
@pytest.mark.parametrize("better", [False, True], ids=["at-limit", "better"])
def test_limit_before_dedup(source, route, tick, side, improvement, better):
    original = original_order(source, route, side)
    value = packet(source, route)
    value["action" if source == "IBKR" else "side"] = side

    def priced(price):
        if source == "IBKR":
            value["execution"]["price"] = f"{price // 100}.{price % 100:02d}"
        else:
            value["trade"]["price_minor"] = price
        return encode(value)

    reports = StockReports()
    bad = priced(original.limit_minor - improvement * tick)
    with pytest.raises(ValueError, match="^LIMIT_VIOLATION$"):
        reports.receive(source, bad, original=original)
    price = original.limit_minor + improvement * tick if better else original.limit_minor
    good = priced(price)
    accepted = reports.receive(source, good, original=original)
    assert accepted.side == side and accepted.execution.price_minor == price
    assert accepted.execution.qty == original.shares
    with pytest.raises(ValueError, match="^LIMIT_VIOLATION$"):
        reports.receive(source, bad, original=original)
    assert reports.receive(source, good, original=original) is None


@pytest.mark.parametrize("source", ["IBKR", "TIGER"])
@pytest.mark.parametrize("route", ["US-S", "HK-S"])
def test_consistent_wrong_fill_does_not_claim_either_key(source, route):
    original = original_order(source, route)
    value = packet(source, route)
    good = encode(value)
    # The packet is internally consistent, including both IDs and the lot conversion.
    if source == "IBKR":
        value["totalQuantity"] = value["execution"]["shares"] = value["position"] = original.shares * 2
    else:
        value["lots"] *= 2
        value["quantity"] = value["trade"]["quantity"] = value["held_shares"] = original.shares * 2
    wrong = encode(value)
    assert convert_stock(source, wrong).execution.qty == original.shares * 2
    reports = StockReports()
    with pytest.raises(ValueError, match="^ORIGINAL_MISMATCH$"):
        reports.receive(source, wrong, original=original)
    assert reports.receive(source, good, original=original).execution.qty == original.shares
    assert reports.receive(source, good, original=original) is None


@pytest.mark.parametrize("source", ["IBKR", "TIGER"])
@pytest.mark.parametrize("route", ["US-S", "HK-S"])
@pytest.mark.parametrize("field", [
    "source", "order_id", "route", "venue", "instrument_id", "currency", "side",
])
def test_original_mismatch_never_consumes_ids(source, route, field):
    original = original_order(source, route)
    changes = {
        "source": dict(source="TIGER" if source == "IBKR" else "IBKR"),
        "order_id": dict(order_id="OTHER"),
        "route": dict(config=replace(original.config, route="HK-S" if route == "US-S" else "US-S")),
        "venue": dict(venue="OTHER"),
        "instrument_id": dict(instrument_id="OTHER"),
        "currency": dict(currency="HKD" if route == "US-S" else "USD"),
        "side": dict(side="SELL"),
    }
    wrong = replace(original, **changes[field])
    raw = encode(packet(source, route))
    reports = StockReports()
    with pytest.raises(ValueError, match="^ORIGINAL_MISMATCH$"):
        reports.receive(source, raw, original=wrong)
    assert reports.receive(source, raw, original=original).order_id == original.order_id
    with pytest.raises(ValueError, match="^ORIGINAL_MISMATCH$"):
        reports.receive(source, raw, original=wrong)
    assert reports.receive(source, raw, original=original) is None


@pytest.mark.parametrize("source", ["IBKR", "TIGER"])
@pytest.mark.parametrize("route", ["US-S", "HK-S"])
def test_original_scope_units_and_rebinding(source, route):
    original = original_order(source, route)
    scope = original.config
    raw = encode(packet(source, route))
    reports = StockReports()
    with pytest.raises(TypeError):
        reports.receive(source, raw)
    for invalid, reason in [
        (None, "INVALID_ORIGINAL"),
        (replace(original, config=replace(scope, account_id="B")), "CONFIG_UNSAFE"),
        (replace(original, config=replace(scope, live_enabled=True)), "CONFIG_UNSAFE"),
        (replace(original, config=replace(scope, allow_options=True)), "CONFIG_UNSAFE"),
        (replace(original, config=replace(scope, route=route[:2] + "-C")), "OPTIONS_DISABLED"),
        (replace(original, lots=original.lots + 1), "INVALID_ORIGINAL_QUANTITY"),
        (replace(original, shares=float(original.shares)), "INVALID_ORIGINAL_QUANTITY"),
        (replace(original, limit_minor=True), "INVALID_ORIGINAL_LIMIT"),
        (replace(original, limit_minor=0), "INVALID_ORIGINAL_LIMIT"),
    ]:
        with pytest.raises(ValueError, match=f"^{reason}$"):
            reports.receive(source, raw, original=invalid)
    if route == "HK-S":
        with pytest.raises(ValueError, match="^INVALID_ORIGINAL_LIMIT$"):
            reports.receive(source, raw, original=replace(original, limit_minor=2001))
    assert reports.receive(source, raw, original=original).qty == original.shares
    # A different, still marketable limit cannot replace the original on replay.
    with pytest.raises(ValueError, match="^ORDER_CONFLICT$"):
        reports.receive(source, raw, original=replace(original, limit_minor=original.limit_minor + 5))
    assert reports.receive(source, raw, original=original) is None


@pytest.mark.parametrize("route", ["US-S", "HK-S"])
@pytest.mark.parametrize("source,status", [("IBKR", "status"), ("TIGER", "state")])
def test_unknown_status_never_consumes_ids(route, source, status):
    reports = StockReports()
    original = original_order(source, route)
    value = packet(source, route)
    unknown = encode({**value, status: "UNMAPPED"})
    with pytest.raises(ValueError, match="^UNKNOWN_STATUS$"):
        reports.receive(source, unknown, original=original)
    assert reports.receive(source, encode(value), original=original).execution is not None
    with pytest.raises(ValueError, match="^UNKNOWN_STATUS$"):
        reports.receive(source, unknown, original=original)
    assert reports.receive(source, encode(value), original=original) is None


@pytest.mark.parametrize("route", ["US-S", "HK-S"])
@pytest.mark.parametrize("source,order,fill,fee,changed", [
    ("IBKR", "orderId", "execution", "commission", "1.26"),
    ("TIGER", "order_id", "trade", "fee_minor", 126),
])
def test_conflicts_do_not_replace_original(route, source, order, fill, fee, changed):
    reports = StockReports()
    original = original_order(source, route)
    value = packet(source, route)
    raw = encode(value)
    reports.receive(source, raw, original=original)
    with pytest.raises(ValueError, match="^ORDER_CONFLICT$"):
        altered = {**value, fill: {**value[fill], fee: changed}}
        reports.receive(source, encode(altered), original=original)
    value[order] = value[fill][order] = "OTHER"
    with pytest.raises(ValueError, match="^EXECUTION_CONFLICT$"):
        reports.receive(source, encode(value), original=replace(original, order_id="OTHER"))
    assert reports.receive(source, raw, original=original) is None


@pytest.mark.parametrize("source,status,fill,wire,expected", [
    ("IBKR", "status", "execution", "Cancelled", "CANCELLED"),
    ("IBKR", "status", "execution", "Rejected", "REJECTED"),
    ("TIGER", "state", "trade", "CANCELED", "CANCELLED"),
    ("TIGER", "state", "trade", "REJECTED", "REJECTED"),
])
def test_unfilled_terminal_has_no_execution(source, status, fill, wire, expected):
    original = original_order(source, "US-S")
    value = packet(source, "US-S")
    value[status] = wire
    with pytest.raises(ValueError, match="^STATUS_MISMATCH$"):
        convert_stock(source, encode(value))
    value[fill] = None
    reports = StockReports()
    with pytest.raises(ValueError, match="^ORIGINAL_MISMATCH$"):
        reports.receive(source, encode(value), original=replace(original, side="SELL"))
    result = reports.receive(source, encode(value), original=original)
    assert result.status == expected and result.execution is None


@pytest.mark.parametrize("field,bad,reason", [
    ("environment", "OTHER", "CONFIG_UNSAFE"),
    ("account_id", "B", "CONFIG_UNSAFE"),
    ("live_enabled", True, "CONFIG_UNSAFE"),
    ("allow_options", True, "CONFIG_UNSAFE"),
    ("contract_id", "HK-C", "OPTIONS_DISABLED"),
    ("source", "IBKR", "SOURCE_MISMATCH"),
    ("venue", "SIM-US-EQ", "CONTRACT_MISMATCH"),
    ("instrument_id", "SYNTH", "CONTRACT_MISMATCH"),
    ("currency", "USD", "CONTRACT_MISMATCH"),
    ("qty_unit", "LOT", "CONTRACT_MISMATCH"),
    ("quantity", 2, "LOT_MISMATCH"),
    ("lots", True, "LOT_MISMATCH"),
    ("held_shares", 2, "INVALID_QUANTITY"),
])
def test_reject_wrong_scope_or_unit(field, bad, reason):
    value = packet("TIGER", "HK-S")
    value[field] = bad
    with pytest.raises(ValueError, match=f"^{reason}$"):
        convert_stock("TIGER", encode(value))


@pytest.mark.parametrize("source,fill,field,bad,reason", [
    ("IBKR", "execution", "commissionCurrency", "USD", "EXECUTION_MISMATCH"),
    ("IBKR", "execution", "commission", "2.301", "INVALID_AMOUNT"),
    ("IBKR", "execution", "shares", 2, "INVALID_FILL"),
    ("IBKR", "execution", "orderId", "OTHER", "EXECUTION_MISMATCH"),
    ("TIGER", "trade", "fee_currency", "USD", "EXECUTION_MISMATCH"),
    ("TIGER", "trade", "fee_minor", False, "INVALID_FILL"),
    ("TIGER", "trade", "price_minor", 2001, "INVALID_FILL"),
    ("TIGER", "trade", "order_id", "OTHER", "EXECUTION_MISMATCH"),
])
def test_reject_invalid_execution(source, fill, field, bad, reason):
    value = packet(source, "HK-S")
    value[fill][field] = bad
    with pytest.raises(ValueError, match=f"^{reason}$"):
        convert_stock(source, encode(value))


@pytest.mark.parametrize("source,fill,fee", [
    ("IBKR", "execution", "commission"),
    ("TIGER", "trade", "fee_minor"),
])
def test_missing_fee_or_fill_is_not_zero(source, fill, fee):
    value = packet(source, "US-S")
    del value[fill][fee]
    with pytest.raises(ValueError, match="^EXECUTION_MISMATCH$"):
        convert_stock(source, encode(value))
    value[fill] = None
    with pytest.raises(ValueError, match="^STATUS_MISMATCH$"):
        convert_stock(source, encode(value))


def test_reject_duplicate_status_before_normalization():
    raw = encode(packet("IBKR", "US-S"))
    ambiguous = raw.replace(b'"status":', b'"status":"UNMAPPED","status":')
    with pytest.raises(ValueError, match="^INVALID_DOCUMENT$"):
        convert_stock("IBKR", ambiguous)


def test_fixed_reports_match_all_originals_before_display(monkeypatch):
    sources = ("IBKR", "TIGER")
    limits = {"US-S": 1001, "HK-S": 2005}
    expected = {(s, r): replace(original_order(s, r), limit_minor=limit)
                for s in sources for r, limit in limits.items()}
    plan, sample, receive = broker_view._stock_plan, broker_view.example, StockReports.receive
    originals, samples, accepted = {}, [], []

    def observe_plan():
        assert not originals
        orders = plan()
        assert orders == expected
        originals.update(orders)
        return orders

    def observe_sample(route):
        # All four original BUYs must exist before reading even the first sample.
        assert originals == expected
        if route in limits:
            samples.append(route)
        return sample(route)

    def observe_receive(receiver, source, raw, *, original):
        route = decode(raw)["contract_id"]
        assert original is originals[source, route]
        report = receive(receiver, source, raw, original=original)
        assert report.order_id == original.order_id
        assert report.execution.execution_id == f"E-{route[:2]}"
        accepted.append((receiver, source, route))
        return report

    monkeypatch.setattr(broker_view, "_stock_plan", observe_plan)
    monkeypatch.setattr(broker_view, "example", observe_sample)
    monkeypatch.setattr(StockReports, "receive", observe_receive)
    result = broker_view.broker_reports()
    assert samples == [route for _, route in expected]
    assert [(s, r) for _, s, r in accepted] == list(expected)
    assert all(receiver is accepted[0][0] for receiver, _, _ in accepted)
    assert result["synthetic"] is True and result["connected"] is False
    assert result["live_enabled"] is False and result["allow_options"] is False
    assert [group["source"] for group in result["sources"]] == list(sources)
    for group in result["sources"]:
        assert group["stocks"] == [
            dict(contract_id="US-S", instrument_id="SYNTH", currency="USD", filled_shares=10,
                 position_shares=17, fee_minor=125, match_status="MATCHED",
                 limit_minor=1001, fill_price_minor=1000),
            dict(contract_id="HK-S", instrument_id="HK_SYNTH", currency="HKD", filled_shares=200,
                 position_shares=300, fee_minor=230, match_status="MATCHED",
                 limit_minor=2005, fill_price_minor=2000),
        ]
        assert [o["contract_id"] for o in group["options"]] == ["US-C", "US-P", "HK-C", "HK-P"]
        assert all(o["status"] == "OPTIONS_DISABLED" for o in group["options"])


@pytest.mark.parametrize("source,route,reason", [
    ("IBKR", "US-S", "ORIGINAL_MISMATCH"),
    ("IBKR", "HK-S", "EXECUTION_MISMATCH"),
    ("TIGER", "US-S", "EXECUTION_MISMATCH"),
    ("TIGER", "HK-S", "LIMIT_VIOLATION"),
])
def test_fixed_reports_one_bad_packet_rejects_batch(monkeypatch, source, route, reason):
    packet_for = broker_view._stock_packet
    good = broker_view.broker_reports()

    def changed_packet(feed, contract, position, fee):
        raw = packet_for(feed, contract, position, fee)
        if (feed, contract) != (source, route):
            return raw
        row = decode(raw)
        if reason == "ORIGINAL_MISMATCH":
            # Both IDs agree on the wire. Only the original order distinguishes them.
            row["orderId"] = row["execution"]["orderId"] = "OTHER"
        elif reason == "LIMIT_VIOLATION":
            row["trade"]["price_minor"] = 2010  # One HK tick above the original limit.
        elif source == "IBKR":
            del row["execution"]["commission"]
        else:
            row["trade"]["fee_currency"] = "HKD"
        return encode(row)

    with monkeypatch.context() as patch:
        patch.setattr(broker_view, "_stock_packet", changed_packet)
        with pytest.raises(ValueError, match="^BROKER_REPORTS_UNAVAILABLE$") as error:
            broker_view.broker_reports()
        assert str(error.value.__cause__) == reason
    assert broker_view.broker_reports() == good
