"""Read-only SIMULATOR/A stock packets. Both wire formats are synthetic fixtures."""

import re
from dataclasses import dataclass

from backend.core.markets.samples import decode, example, identifier, positive
from backend.simulator.markets.evidence import Config, instant, require


@dataclass(frozen=True, slots=True)
class Execution:
    execution_id: str
    qty: int
    price_minor: int
    fee_minor: int


@dataclass(frozen=True, slots=True)
class StockReport:
    source: str
    account_id: str
    route: str
    instrument_id: str
    currency: str
    at: str
    order_id: str
    side: str
    status: str
    qty: int
    position_qty: int
    execution: Execution | None
    qty_unit: str = "SHARE"


_HEADER = {"environment", "account_id", "live_enabled", "allow_options", "source",
           "contract_id", "venue", "instrument_id", "currency", "qty_unit", "at"}
_IBKR = {"orderId", "action", "totalQuantity", "status", "position", "execution"}
_TIGER = {"order_id", "side", "quantity", "lots", "state", "held_shares", "trade"}


def _minor(text):
    require(type(text) is str and re.fullmatch(r"(0|[1-9][0-9]{0,6})\.[0-9]{2}", text),
            "INVALID_AMOUNT")
    return int(text.replace(".", ""))


def _status(value, known):
    require(type(value) is str and value in known, "UNKNOWN_STATUS")
    return known[value]


def _ibkr(packet):
    status = _status(packet["status"], {"Filled": "FILLED", "Cancelled": "CANCELLED",
                                        "Rejected": "REJECTED"})
    fill = packet["execution"]
    if fill is not None:
        require(type(fill) is dict and set(fill) == {
            "orderId", "execId", "shares", "price", "commission", "commissionCurrency"
        } and fill["orderId"] == packet["orderId"]
                and fill["commissionCurrency"] == packet["currency"], "EXECUTION_MISMATCH")
        fill = Execution(fill["execId"], fill["shares"], _minor(fill["price"]), _minor(fill["commission"]))
    return packet["orderId"], packet["action"], packet["totalQuantity"], packet["position"], status, fill


def _tiger(packet, lot):
    status = _status(packet["state"], {"FILLED": "FILLED", "CANCELED": "CANCELLED",
                                       "REJECTED": "REJECTED"})
    require(positive(packet["lots"]) and packet["lots"] * lot == packet["quantity"], "LOT_MISMATCH")
    fill = packet["trade"]
    if fill is not None:
        require(type(fill) is dict and set(fill) == {
            "order_id", "trade_id", "quantity", "price_minor", "fee_minor", "fee_currency"
        } and fill["order_id"] == packet["order_id"]
                and fill["fee_currency"] == packet["currency"], "EXECUTION_MISMATCH")
        fill = Execution(fill["trade_id"], fill["quantity"], fill["price_minor"], fill["fee_minor"])
    return packet["order_id"], packet["side"], packet["quantity"], packet["held_shares"], status, fill


def convert_stock(source: str, raw: bytes) -> StockReport:
    """Convert one complete local packet. No account mutations, submission or retry."""
    require(type(raw) is bytes and type(source) is str and source in ("IBKR", "TIGER"), "INVALID_SOURCE")
    packet = decode(raw)
    require(set(packet) == _HEADER | (_IBKR if source == "IBKR" else _TIGER)
            and packet["source"] == source, "SOURCE_MISMATCH")
    route = packet["contract_id"]
    Config(packet["environment"], packet["account_id"], packet["live_enabled"],
           packet["allow_options"], route).check()
    rule = example(route)["binding"]
    require(all(packet[k] == rule[k] for k in ("venue", "instrument_id", "currency", "qty_unit")),
            "CONTRACT_MISMATCH")
    instant(packet["at"])
    lot = rule["lot_size"]
    order, side, qty, held, status, fill = _ibkr(packet) if source == "IBKR" else _tiger(packet, lot)
    require(identifier(order) and side in ("BUY", "SELL"), "INVALID_ORDER")
    require(positive(qty) and qty % lot == 0 and type(held) is int
            and 0 <= held <= 999_999_999 and held % lot == 0, "INVALID_QUANTITY")
    require((status == "FILLED") == (fill is not None), "STATUS_MISMATCH")
    if fill is not None:
        require(identifier(fill.execution_id) and positive(fill.qty) and fill.qty == qty
                and positive(fill.price_minor) and fill.price_minor % rule["tick_minor"] == 0
                and type(fill.fee_minor) is int and 0 <= fill.fee_minor <= 999_999_999, "INVALID_FILL")
    return StockReport(source, packet["account_id"], route, rule["instrument_id"], rule["currency"],
                       packet["at"], order, side, status, qty, held, fill)


class StockReports:
    """One local run, one terminal packet per order. Never sum position snapshots."""

    def __init__(self):
        self._orders = {}
        self._executions = set()

    def receive(self, source: str, raw: bytes) -> StockReport | None:
        report = convert_stock(source, raw)
        scope = (source, report.account_id)
        key = (*scope, report.order_id)
        prior = self._orders.get(key)
        if prior is not None:
            require(prior == report, "ORDER_CONFLICT")
            return None
        if report.execution is not None:
            execution_key = (*scope, report.execution.execution_id)
            require(execution_key not in self._executions, "EXECUTION_CONFLICT")
            self._executions.add(execution_key)
        self._orders[key] = report
        return report
