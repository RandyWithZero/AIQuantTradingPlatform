"""Join the isolated replay and terminal marks only for the personal GET."""

from dataclasses import asdict

from backend.core.markets.samples import decode, encode
from backend.options.chain import Context
from backend.options.lifecycle import stress
from backend.options.lifecycle.index import read_index
from tools.option_replay import __main__ as replay


def _checked_contract(route, contract, context):
    # Match Core's entire event stream to the pinned option projection. Comparing
    # JSON also distinguishes an integer count from a boolean or floating point.
    source = read_index(route=route, context=context)
    position = decode(source.positions_raw)[route]
    binding = position["binding"]
    terms = binding["terms"]
    history = decode(source.history_raw)
    rows = source.projection.rows
    reversals = {row.target: row.event_id for row in rows if row.kind == "REVERSE"}
    cash, shares = history["initial_cash_minor"], history["initial_shares"]
    events = []
    for row in rows:
        events.append(dict(asdict(row), cash_before_minor=cash, shares_before=shares,
                           reversed_by=reversals.get(row.event_id)))
        cash, shares = row.cash_minor, row.shares
    expected = dict(contract_id=route, market=binding["market"], currency=binding["currency"],
                    contracts=position["qty"], side=position["side"], terms=terms,
                    exercise_style=history["exercise_style"], settlement=history["settlement"],
                    status="OPTIONS_DISABLED", events=events)
    if encode(contract) != encode(expected):
        raise ValueError("OPTION_HISTORY_MISMATCH")

    # Check both marks against the event deltas, including any reversals.
    # Only publish the module's output, never a repaired or partial result.
    marks = asdict(stress.terminal_stress(route=route, context=context))
    net = sum(event["shares_delta"] for event in contract["events"])
    change = sum(event["cash_delta_minor"] for event in contract["events"])
    prices = [terms["strike_minor"] * factor // 10 for factor in (9, 11)]
    expected_marks = dict(
        contract_id=route, currency=contract["currency"], contracts=contract["contracts"],
        multiplier=terms["multiplier"], shares_per_contract=terms["deliverable"]["qty"],
        net_shares=net, status="OPTIONS_DISABLED",
        points=[dict(spot_minor=price, pnl_minor=change + net * price) for price in prices],
    )
    if (net != shares - history["initial_shares"] or change != cash - history["initial_cash_minor"]
            or encode(marks) != encode(expected_marks)):
        raise ValueError("OPTION_STRESS_MISMATCH")
    return dict(contract, stress=marks)


def option_replay():
    context = Context(**decode(replay._PLAN.read_bytes())["context"])
    report = replay.report()
    header = dict(environment="SIMULATOR", account_id="A", live_enabled=False, allow_options=False)
    if not isinstance(report, dict) or not isinstance(report.get("contracts"), list):
        raise ValueError("OPTION_REPORT_INVALID")
    if encode({k: v for k, v in report.items() if k != "contracts"}) != encode(header):
        raise ValueError("OPTION_SCOPE_MISMATCH")
    routes = ("US-C", "US-P", "HK-C", "HK-P")
    contracts = [_checked_contract(route, contract, context)
                 for route, contract in zip(routes, report["contracts"], strict=True)]
    return dict(header, contracts=contracts)
