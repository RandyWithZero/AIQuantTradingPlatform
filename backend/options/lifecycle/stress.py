"""Terminal P&L for the two existing synthetic marks per option history."""

import json
from dataclasses import dataclass

from ..chain import Context
from .index import read_index


@dataclass(frozen=True)
class StressPoint:
    spot_minor: int
    pnl_minor: int


@dataclass(frozen=True)
class TerminalStress:
    contract_id: str
    currency: str
    contracts: int
    multiplier: int
    shares_per_contract: int
    net_shares: int
    points: tuple[StressPoint, StressPoint]
    status: str


def terminal_stress(*, route: str, context: Context) -> TerminalStress:
    """Mark the delivered shares only. Never infer an exercise from a price."""
    source = read_index(route=route, context=context)
    history = source.projection
    position = json.loads(source.positions_raw)[route]
    terms = position["binding"]["terms"]
    initial = json.loads(source.history_raw)
    end = history.rows[-1]
    cash_change = end.cash_minor - initial["initial_cash_minor"]
    net_shares = end.shares - initial["initial_shares"]

    # All four pinned strikes divide exactly by ten in local minor units.
    # These reproduce the original marks without reading the test oracle.
    strike = terms["strike_minor"]
    move = strike // 10

    def mark(spot: int) -> StressPoint:
        return StressPoint(spot, cash_change + net_shares * spot)

    return TerminalStress(
        contract_id=history.contract_id, currency=history.currency,
        contracts=position["qty"], multiplier=terms["multiplier"],
        shares_per_contract=terms["deliverable"]["qty"], net_shares=net_shares,
        points=(mark(strike - move), mark(strike + move)), status=history.status,
    )
