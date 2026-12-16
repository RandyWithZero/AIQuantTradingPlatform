"""Immutable adapter inputs. Never deserialize these records from an order."""

from dataclasses import dataclass

from backend.data.quotes import Quote
from backend.options.chain import Context


@dataclass(frozen=True)
class Session:
    boundary: Context
    principal: str
    role: str
    operation: str


@dataclass(frozen=True)
class Limits:
    order_shares: int
    order_cents: int
    total_shares: int
    exposure_cents: int
    concentration_bps: int
    spread_cents: int
    daily_loss_cents: int
    drawdown_cents: int
    orders_per_minute: int


@dataclass(frozen=True)
class Mandate:
    scope: tuple[str, str]
    strategy_run_id: str
    strategy_version: str
    market: str
    instrument: str
    security_type: str
    side: str
    order_type: str
    tif: str
    currency: str
    tick_cents: int
    fee_cents: int
    valid_from: str
    expires_at: str
    risk_version: int
    policy_hash: str
    limits: Limits


@dataclass(frozen=True)
class Exposure:
    """One remaining buy, possibly visible in multiple projections."""
    scope: tuple[str, str]
    intent_id: str
    reservation_id: str
    instrument: str
    currency: str
    state: str
    shares: int
    limit_cents: int
    reserved_cents: int


@dataclass(frozen=True)
class Portfolio:
    scope: tuple[str, str]
    snapshot_id: str
    as_of: str
    currency: str
    cash_cents: int  # gross, before holds
    shares: int
    reserved_cents: int
    outstanding: tuple[Exposure, ...]
    daily_loss_cents: int
    drawdown_cents: int
    recent_orders: int  # other orders in the trailing minute
    complete: bool


@dataclass(frozen=True)
class Inputs:
    session: Session
    mandate: Mandate
    signal: bytes
    evidence: bytes
    portfolio: Portfolio
    quote: Quote
    now: str
    clock_skew_ms: int
    kill_switch: bool
    frozen: bool
    connected: bool
    healthy: bool
    reconciled: bool
    entitled: bool
    strategy_enabled: bool
    revoked: bool
    risk_version: int


@dataclass(frozen=True)
class Keys:
    event_id: str
    decision_id: str
    authorization_id: str
    reservation_id: str


@dataclass(frozen=True)
class Intake:
    """Both unique-key reads under the same account lock. Empty tuples mean known absent."""
    scope: tuple[str, str]
    by_key: tuple[bytes, ...]
    by_id: tuple[bytes, ...]
    locked: bool


@dataclass(frozen=True)
class Verdict:
    reasons: tuple[str, ...]
    detail: str = ""

    @property
    def passed(self):
        return self.reasons == ()

    @property
    def primary(self):
        return self.reasons[0] if self.reasons else None


@dataclass(frozen=True)
class Plan:
    verdict: Verdict
    decision: bytes | None = None
    issuance: bytes | None = None
    reservation: Exposure | None = None
    binding_hash: str | None = None
    replay_id: str | None = None
