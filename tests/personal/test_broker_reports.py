"""Local synthetic packets only. No demo runtime or account connection."""
from pathlib import Path

import pytest

from backend.core.markets.samples import decode, encode
from backend.personal.broker_reports import Execution, StockReport, StockReports, convert_stock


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
        value = packet(source, route)
        raw = encode(value)
        expected = StockReport(
            source, "A", route, instrument, currency, value["at"], f"O-{route[:2]}",
            "BUY", "FILLED", qty, qty, Execution(f"E-{route[:2]}", qty, price, fee), "SHARE",
        )
        assert reports.receive(source, raw) == expected
        assert reports.receive(source, raw) is None


@pytest.mark.parametrize("source,position_field", [("IBKR", "position"), ("TIGER", "held_shares")])
@pytest.mark.parametrize("route,filled,held", [("US-S", 10, 17), ("HK-S", 200, 300)])
def test_position_includes_prior_shares(source, position_field, route, filled, held):
    value = packet(source, route)
    value[position_field] = held
    report = convert_stock(source, encode(value))

    assert report.qty_unit == "SHARE"
    assert report.qty == filled
    assert report.execution is not None
    assert report.execution.qty == filled
    assert report.position_qty == held
    if source == "TIGER" and route == "HK-S":
        assert value["lots"] * 100 == report.execution.qty


@pytest.mark.parametrize("route", ["US-S", "HK-S"])
@pytest.mark.parametrize("source,status", [("IBKR", "status"), ("TIGER", "state")])
def test_unknown_status_never_consumes_ids(route, source, status):
    reports = StockReports()
    value = packet(source, route)
    unknown = encode({**value, status: "UNMAPPED"})
    with pytest.raises(ValueError, match="^UNKNOWN_STATUS$"):
        reports.receive(source, unknown)
    assert reports.receive(source, encode(value)).execution is not None
    with pytest.raises(ValueError, match="^UNKNOWN_STATUS$"):
        reports.receive(source, unknown)
    assert reports.receive(source, encode(value)) is None


@pytest.mark.parametrize("route", ["US-S", "HK-S"])
@pytest.mark.parametrize("source,order,fill,fee,changed", [
    ("IBKR", "orderId", "execution", "commission", "1.26"),
    ("TIGER", "order_id", "trade", "fee_minor", 126),
])
def test_conflicts_do_not_replace_original(route, source, order, fill, fee, changed):
    reports = StockReports()
    value = packet(source, route)
    raw = encode(value)
    reports.receive(source, raw)
    with pytest.raises(ValueError, match="^ORDER_CONFLICT$"):
        reports.receive(source, encode({**value, fill: {**value[fill], fee: changed}}))
    value[order] = value[fill][order] = "OTHER"
    with pytest.raises(ValueError, match="^EXECUTION_CONFLICT$"):
        reports.receive(source, encode(value))
    assert reports.receive(source, raw) is None


@pytest.mark.parametrize("source,status,fill,wire,expected", [
    ("IBKR", "status", "execution", "Cancelled", "CANCELLED"),
    ("IBKR", "status", "execution", "Rejected", "REJECTED"),
    ("TIGER", "state", "trade", "CANCELED", "CANCELLED"),
    ("TIGER", "state", "trade", "REJECTED", "REJECTED"),
])
def test_unfilled_terminal_has_no_execution(source, status, fill, wire, expected):
    value = packet(source, "US-S")
    value[status] = wire
    with pytest.raises(ValueError, match="^STATUS_MISMATCH$"):
        convert_stock(source, encode(value))
    value[fill] = None
    result = convert_stock(source, encode(value))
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
