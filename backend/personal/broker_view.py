"""Fixed, synthetic inbound reports for the desk. No engine or account state."""

from pathlib import Path

from backend.core.markets.samples import decode, encode, example
from backend.options.broker_reports import convert_option
from backend.options.chain import Context

from .broker_reports import convert_stock


_OPTION_PLAN = Path(__file__).resolve().parents[2] / "fixtures/synthetic/options/market.json"


def _stock(source, route, position, fee):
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

    report = convert_stock(source, encode(packet))
    fill = report.execution
    if report.route != route or report.status != "FILLED" or fill is None:
        raise ValueError("INVALID_STOCK_SAMPLE")
    return dict(contract_id=report.route, instrument_id=report.instrument_id,
                currency=report.currency, filled_shares=fill.qty,
                position_shares=report.position_qty, fee_minor=fill.fee_minor)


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
        context = Context(**decode(_OPTION_PLAN.read_bytes())["context"])
        for source in ("IBKR", "TIGER"):
            stocks = [_stock(source, "US-S", position=17, fee=125),
                      _stock(source, "HK-S", position=300, fee=230)]
            options = [_option(source, route, context) for route in ("US-C", "US-P", "HK-C", "HK-P")]
            sources.append(dict(source=source, stocks=stocks, options=options))
    except (OSError, KeyError, TypeError, ValueError, RuntimeError) as exc:
        raise ValueError("BROKER_REPORTS_UNAVAILABLE") from exc
    return dict(synthetic=True, connected=False, live_enabled=False, allow_options=False,
                sources=sources)
