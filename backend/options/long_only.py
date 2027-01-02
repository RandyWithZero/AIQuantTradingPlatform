"""Synthetic one-contract buyer trials. No execution or account interfaces."""

from collections.abc import Iterable
from dataclasses import dataclass

from backend.data import market_quotes

from .chain import Context, Rejected
from .market import _check_context, _load_rules


INITIAL_MINOR = 1_000_000
FEE_MINOR = 100


@dataclass(frozen=True)
class Segment:
    session: tuple[str, str] | None
    quote_ids: tuple[str, ...]
    outcome: str
    entry_minor: int | None
    exit_minor: int | None
    fees_minor: int
    cash_minor: int
    net_minor: int | None


@dataclass(frozen=True)
class Trial:
    route: str
    currency: str
    multiplier: int
    shares_per_contract: int
    segments: tuple[Segment, ...]
    cash_minor: int
    fees_minor: int
    open_contracts: int
    net_minor: int | None
    status: str = "OPTIONS_DISABLED"


def _rising(first_sum: int, second_sum: int) -> bool:
    # The common midpoint denominator cancels, including for half-cent mids.
    return (second_sum - first_sum) * 10_000 > first_sum * 100


def _segment(session, quotes, multiplier, opening):
    cash = opening
    entry = exit_price = None
    fees = 0

    def result(outcome):
        used = {"NOT_TRIGGERED": 2, "INSUFFICIENT_CASH": 3}.get(outcome, len(quotes))
        ids = tuple(q.snapshot_id for q in quotes[:used])
        return Segment(session, ids, outcome, entry, exit_price, fees, cash,
                       None if entry is not None and exit_price is None else cash - opening)

    if len(quotes) < 2:
        return result("INSUFFICIENT_DATA")
    first, second = quotes[:2]
    if not _rising(first.bid_minor + first.ask_minor, second.bid_minor + second.ask_minor):
        return result("NOT_TRIGGERED")
    if len(quotes) < 3:
        return result("NO_ENTRY")
    debit = quotes[2].ask_minor * multiplier + FEE_MINOR
    if debit > cash:
        return result("INSUFFICIENT_CASH")
    entry = quotes[2].ask_minor
    cash -= debit
    fees = FEE_MINOR
    if len(quotes) < 4:
        return result("OPEN")
    credit = quotes[3].bid_minor * multiplier - FEE_MINOR
    if cash + credit < 0:
        return result("OPEN_FEE_SHORTFALL")
    exit_price = quotes[3].bid_minor
    cash += credit
    fees += FEE_MINOR
    return result("CLOSED")


def long_only_trial(route: str, observations: Iterable[tuple[str, bytes]], *, context: Context) -> Trial:
    """Consume (trusted decision UTC, raw market-v2 quote) pairs in arrival order."""
    _check_context(context)
    rules = _load_rules()
    rule = rules["contracts"].get(route) if type(route) is str else None
    if not rule or rule["security_type"] != "OPTION":
        raise Rejected("ROUTE_MISMATCH")
    terms = rule["terms"]
    calendar = rules["calendars"][rule["calendar_id"]]
    multiplier = terms["multiplier"]
    seen = {}
    segments = []
    quotes = []
    cash = INITIAL_MINOR
    session = last_at = previous_at = None
    for at, raw in observations:
        now = market_quotes._instant(at)
        if last_at is not None and at < last_at:
            raise Rejected("CLOCK_UNTRUSTED")
        last_at = at
        # Check identity before filtering an incomplete or repeated update.
        doc = market_quotes._decode(raw)
        if not isinstance(doc.get("snapshot"), dict):
            raise Rejected("SNAPSHOT_MISSING")
        key = doc.get("snapshot_id")
        if type(key) is not str or not key.strip():
            raise Rejected("SNAPSHOT_MISSING")
        if key in seen:
            if seen[key] != raw:
                raise Rejected("SNAPSHOT_CONFLICT")
            continue
        seen[key] = raw
        try:
            q = market_quotes.screen(route, at, raw)
        except ValueError as exc:
            # Missing sides and out-of-window ticks cannot fill a slot.
            if str(exc) in ("SNAPSHOT_MISSING", "SESSION_CLOSED", "QUOTE_STALE",
                            "QUOTE_DELAYED", "TRADING_ENDED", "EXPIRED"):
                continue
            raise
        if q.contract_status != "OPTIONS_DISABLED":
            raise Rejected("CONFIG_UNSAFE")
        # A late delivery of a pre-decision price is not a subsequent tick.
        if previous_at is not None and q.as_of <= previous_at:
            raise Rejected("QUOTE_SEQUENCE_INVALID")
        previous_at = at
        current = market_quotes._session(now, calendar, terms)
        if current != session:
            if session is not None:
                done = _segment(session, quotes, multiplier, cash)
                segments.append(done)
                cash = done.cash_minor
                if done.net_minor is None:
                    break  # An open leg cannot be liquidated or replaced after the break.
            session, quotes = current, []
        if len(quotes) < 4:
            quotes.append(q)
    else:
        segments.append(_segment(session, quotes, multiplier, cash))

    cash = segments[-1].cash_minor
    outstanding = segments[-1].net_minor is None
    return Trial(route, rule["currency"], multiplier, terms["deliverable"]["qty"],
                 tuple(segments), cash, sum(s.fees_minor for s in segments),
                 int(outstanding), None if outstanding else cash - INITIAL_MINOR)
