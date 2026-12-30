"""Fixed, synthetic inbound reports for the desk. No engine or account state."""

from pathlib import Path

from backend.core.markets.samples import decode, encode, example
from backend.options.broker_reports import convert_option
from backend.options.chain import Context
from backend.simulator.markets.evidence import Config

from .broker_reports import OriginalStockOrder, StockReports


_OPTION_PLAN = Path(__file__).resolve().parents[2] / "fixtures/synthetic/options/market.json"
_SOURCES = ("IBKR", "TIGER")


def _stock_plan():
    # Fixed local originals, independent of the market-v2 packets and the demo book.
    plan = {}
    for source in _SOURCES:
        plan[source, "US-S"] = OriginalStockOrder(
            source=source, config=Config("SIMULATOR", "A", False, False, "US-S"),
            order_id="O-US", venue="SIM-US-EQ", instrument_id="SYNTH",
            currency="USD", side="BUY", shares=10, lots=10, limit_minor=1001,
        )
        plan[source, "HK-S"] = OriginalStockOrder(
            source=source, config=Config("SIMULATOR", "A", False, False, "HK-S"),
            order_id="O-HK", venue="SIM-HK-EQ", instrument_id="HK_SYNTH",
            currency="HKD", side="BUY", shares=200, lots=2, limit_minor=2005,
        )
    return plan


def _stock_packet(source, route, position, fee):
    # Use the pinned market-v2 sample, including its share/lot distinction.
    row = example(route)
    binding = row["binding"]
    qty, price = row["qty"], row["price_minor"]
    currency = binding["currency"]
    order, execution = "O-" + binding["market"], "E-" + binding["market"]
    packet = dict(source=source, environment=row["environment"], account_id=row["account_id"],
                  live_enabled=False, allow_options=False, contract_id=row["contract_id"],
                  venue=binding["venue"], instrument_id=binding["instrument_id"],
                  currency=currency, qty_unit=binding["qty_unit"], at=row["as_of"])
    if source == "IBKR":
        packet.update(orderId=order, action=row["side"], totalQuantity=qty,
                      status="Filled", position=position, execution=dict(
                          orderId=order, execId=execution, shares=qty,
                          price=f"{price // 100}.{price % 100:02d}",
                          commission=f"{fee // 100}.{fee % 100:02d}", commissionCurrency=currency))
    else:
        packet.update(order_id=order, side=row["side"], quantity=qty, lots=row["lots"],
                      state="FILLED", held_shares=position, trade=dict(
                          order_id=order, trade_id=execution, quantity=qty,
                          price_minor=price, fee_minor=fee, fee_currency=currency))

    return encode(packet)


def _stock(reports, original, source, route, position, fee):
    raw = _stock_packet(source, route, position, fee)
    report = reports.receive(source, raw, original=original)
    if (report is None or report.route != route or report.status != "FILLED"
            or report.execution is None):
        raise ValueError("INVALID_STOCK_SAMPLE")
    fill = report.execution
    return dict(contract_id=report.route, instrument_id=report.instrument_id,
                currency=report.currency, filled_shares=fill.qty,
                position_shares=report.position_qty, fee_minor=fill.fee_minor,
                match_status="MATCHED", limit_minor=original.limit_minor,
                fill_price_minor=fill.price_minor)


def _option(source, route, context):
    row = example(route)
    row["at"] = row.pop("as_of")
    binding, qty = row.pop("binding"), row.pop("qty")
    if source == "IBKR":
        row.update(contract=binding, position=qty, priceMinor=row.pop("price_minor"),
                   action=row.pop("side"))
    else:
        row.update(instrument=binding, held_contracts=qty)
    row.update(source=source, event_id="sample-" + route, live_enabled=False, allow_options=False)
    report = convert_option(source, encode(row), route=route, context=context)
    preview = report.preview
    if report.status != "OPTIONS_DISABLED":
        raise ValueError("INVALID_OPTION_SAMPLE")
    return dict(contract_id=preview.contract_id, instrument_id=preview.instrument_id,
                currency=preview.currency, contracts=preview.qty, multiplier=preview.terms.multiplier,
                shares_per_contract=preview.terms.deliverable.qty,
                deliverable_shares=preview.deliverable_shares, status=report.status)


def broker_reports() -> dict:
    """Build both sources together or raise. Never cache a partial or previous view."""
    sources = []
    try:
        plan = _stock_plan()
        reports = StockReports()
        context = Context(**decode(_OPTION_PLAN.read_bytes())["context"])
        for source in _SOURCES:
            stocks = [_stock(reports, plan[source, "US-S"], source, "US-S", position=17, fee=125),
                      _stock(reports, plan[source, "HK-S"], source, "HK-S", position=300, fee=230)]
            options = [_option(source, route, context) for route in ("US-C", "US-P", "HK-C", "HK-P")]
            sources.append(dict(source=source, stocks=stocks, options=options))
    except (OSError, KeyError, TypeError, ValueError, RuntimeError) as exc:
        raise ValueError("BROKER_REPORTS_UNAVAILABLE") from exc
    return dict(synthetic=True, connected=False, live_enabled=False, allow_options=False,
                sources=sources)
