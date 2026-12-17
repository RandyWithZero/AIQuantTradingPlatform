"""Local market-v2 evidence checks. Never adapt a snapshot to a v1 event."""

import json
import re
from dataclasses import astuple, dataclass
from datetime import datetime, timedelta
from hashlib import sha256

from backend.data.market_quotes import MarketQuote, screen, visible
from backend.data.outbox import SCOPE
from backend.options.chain import Context
from backend.options.market import preview_market
from backend.risk.model import Exposure, Limits, Mandate, Portfolio, Session

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}")
_ROLES = {"PREVIEW": "RISK", "ENTRY": "RISK", "T1": "RISK",
          "T2": "EXECUTOR", "CALL": "EXECUTOR", "H3": "LOCAL_SIM",
          "CANCEL": "RECOVERY", "RECONCILE": "RECOVERY"}


@dataclass(frozen=True)
class Request:
    """Untrusted query in DATA-02 format, plus identity and original quote reference."""
    key: str
    intent_id: str
    strategy_run_id: str
    strategy_version: str
    expires_at: str
    quote_hash: str
    raw: bytes


@dataclass(frozen=True)
class Evidence:
    """Read from the trusted simulator under the account lock, never from Request."""
    session: Session
    now: str
    clock_skew_ms: int
    history: tuple[bytes, ...]
    mandate: Mandate | None
    portfolio: Portfolio | None
    risk_version: int
    policy_hash: str
    strategy_enabled: bool
    entitled: bool
    connected: bool
    healthy: bool
    reconciled: bool
    frozen: bool
    revoked: bool
    kill_switch: bool


def require(ok, code):
    if not ok:
        raise ValueError(code)


def identifier(value):
    return type(value) is str and _ID.fullmatch(value) is not None


def _natural(value, minimum=0):
    return type(value) is int and minimum <= value < 10**20


def instant(value):
    try:
        result = datetime.fromisoformat(value)
        if (type(value) is str and value.endswith("Z")
                and result.isoformat(timespec="milliseconds").replace("+00:00", "Z") == value):
            return result
    except (ValueError, TypeError):
        pass
    raise ValueError("CLOCK_UNTRUSTED")


def access(session, stage):
    require(type(session) is Session and type(session.boundary) is Context, "FORBIDDEN")
    b = session.boundary
    require((b.environment, b.account_id) == SCOPE, "SCOPE_INVALID")
    require(b.permitted is True and b.trusted_source is True and b.scope_matches is True
            and identifier(session.principal) and session.operation == stage
            and session.role == _ROLES[stage], "FORBIDDEN")
    require(b.live_enabled is False and b.allow_options is False, "CONFIG_UNSAFE")
    require(b.schema_version == "2.0.0", "VERSION_INVALID")


def recovery_access(session: Session, operation: str) -> bool:
    """Independent ACL. Only the caller can authenticate the original existing order."""
    if operation not in ("CANCEL", "RECONCILE"):
        return False
    try:
        access(session, operation)
        return True
    except ValueError:
        return False


def market(route: str, req: Request, ctx: Evidence):
    require(_natural(ctx.clock_skew_ms) and ctx.clock_skew_ms == 0, "CLOCK_UNTRUSTED")
    # screen validates all six references, units, dates and integer tokens before parsing.
    query = screen(route, ctx.now, req.raw)
    require(ctx.entitled is True, "ENTITLEMENT_MISSING")
    require(type(ctx.history) is tuple, "SNAPSHOT_MISSING")
    quote = visible(route, ctx.now, ctx.history)
    require(req.quote_hash == sha256(quote.raw).hexdigest(), "QUOTE_MISMATCH")
    data = json.loads(req.raw.decode("utf-8"))
    source = json.loads(quote.raw.decode("utf-8"))
    sample = data.pop("snapshot")
    source.pop("snapshot")
    # The only non-static snapshot fields besides as_of are query side/price/qty/lots.
    require(data == source and query.as_of == quote.as_of, "QUOTE_MISMATCH")
    require(data["adjustment_version"] == "raw-v1", "ADJUSTMENT_UNKNOWN")
    if route in ("US-S", "HK-S"):
        require(query.contract_status == quote.contract_status == "CONTRACT_VALID", "ROUTE_MISMATCH")
    else:
        preview_market(json.dumps(sample), route=route, context=ctx.session.boundary)
    return sample, quote


def account_stop(ctx: Evidence) -> str | None:
    """Account observations are independent of the route's primary rejection."""
    if ctx.kill_switch is not False:
        return "KILL_SWITCH"
    if ctx.frozen is not False:
        return "ACCOUNT_FROZEN"
    if ctx.connected is not True or ctx.healthy is not True or ctx.reconciled is not True:
        return "HEALTH_UNKNOWN"
    if ctx.revoked is not False:
        return "AUTH_EXPIRED"
    if ctx.strategy_enabled is not True:
        return "POLICY_MISMATCH"
    return None


def authorize(ctx: Evidence, req: Request, sample: dict):
    m = ctx.mandate
    rule = sample["binding"]
    require(type(m) is Mandate and m.scope == SCOPE and identifier(m.strategy_run_id)
            and identifier(m.strategy_version) and m.strategy_run_id == req.strategy_run_id
            and m.strategy_version == req.strategy_version and m.market == rule["market"]
            and m.instrument == rule["instrument_id"] and m.currency == rule["currency"]
            and m.security_type == "STOCK" and m.side == sample["side"] == "BUY"
            and m.order_type == "LIMIT" and m.tif == "DAY"
            and _natural(m.tick_cents, 1) and m.tick_cents == rule["tick_minor"]
            and _natural(m.fee_cents) and m.fee_cents == 0, "AUTH_SCOPE_MISMATCH")
    now = instant(ctx.now)
    require(instant(m.valid_from) <= now < min(
        instant(m.expires_at), instant(req.expires_at)), "AUTH_EXPIRED")
    require(_natural(m.risk_version, 1) and m.risk_version == ctx.risk_version
            and ctx.policy_hash == m.policy_hash and re.fullmatch("[0-9a-f]{64}", m.policy_hash),
            "POLICY_MISMATCH")


def check_limits(ctx: Evidence, sample: dict, quote: MarketQuote, local: tuple[Exposure, ...],
                 recent: int, candidate: Exposure, *, recheck: bool):
    """Gross cash and positions for one currency. Count each remaining buy exactly once."""
    p, limits = ctx.portfolio, ctx.mandate.limits
    rule = sample["binding"]
    require(type(p) is Portfolio and p.scope == SCOPE and p.currency == quote.currency
            and p.complete is True and identifier(p.snapshot_id) and type(p.outstanding) is tuple
            and all(_natural(n) for n in (p.cash_cents, p.shares, p.reserved_cents,
                                          p.daily_loss_cents, p.drawdown_cents, p.recent_orders))
            and p.shares % rule["qty_step"] == 0, "PORTFOLIO_UNKNOWN")
    require(timedelta(0) <= instant(ctx.now) - instant(p.as_of) < timedelta(seconds=5),
            "POSITIONS_STALE")
    require(type(limits) is Limits and all(_natural(n) for n in astuple(limits))
            and limits.concentration_bps <= 10000, "LIMITS_UNKNOWN")
    orders, holds = {}, {}
    for row in p.outstanding:
        require(type(row) is Exposure and row.scope == SCOPE and row.currency == p.currency
                and row.instrument == rule["instrument_id"] and identifier(row.intent_id)
                and identifier(row.reservation_id) and row.state in ("READY", "ATTEMPTED", "OPEN")
                and _natural(row.shares, 1) and row.shares % rule["qty_step"] == 0
                and _natural(row.limit_cents, 1) and row.limit_cents % rule["tick_minor"] == 0
                and _natural(row.reserved_cents, 1)
                and row.shares * row.limit_cents == row.reserved_cents
                and orders.setdefault(row.intent_id, row) == row
                and holds.setdefault(row.reservation_id, row) == row, "EXPOSURE_UNKNOWN")
    require(sum(r.reserved_cents for r in orders.values()) == p.reserved_cents, "RESERVATION_MISMATCH")
    # The local book is separate from external outstanding orders. Overlap is ambiguous.
    for row in local:
        require(row.intent_id not in orders and row.reservation_id not in holds, "INTENT_CONFLICT")
        orders[row.intent_id] = row
        holds[row.reservation_id] = row
    if recheck:
        require(orders.pop(candidate.intent_id, None) == candidate, "RESERVATION_MISMATCH")
    else:
        require(candidate.intent_id not in orders and candidate.reservation_id not in holds, "INTENT_CONFLICT")
    qty, price = sample["qty"], sample["price_minor"]
    cost = qty * price
    total = p.shares + sum(row.shares for row in orders.values()) + qty
    held = sum(row.reserved_cents for row in orders.values())
    value = p.shares * quote.ask_minor + qty * max(price, quote.ask_minor)
    value += sum(row.shares * max(row.limit_cents, quote.ask_minor) for row in orders.values())
    equity = p.cash_cents + p.shares * quote.bid_minor
    require(held + cost <= p.cash_cents and qty <= limits.order_shares and cost <= limits.order_cents
            and total <= limits.total_shares and value <= limits.exposure_cents
            and value * 10000 <= equity * limits.concentration_bps
            and quote.ask_minor - quote.bid_minor <= limits.spread_cents
            and p.daily_loss_cents < limits.daily_loss_cents and p.drawdown_cents < limits.drawdown_cents
            and p.recent_orders + recent < limits.orders_per_minute, "LIMIT_EXCEEDED")
