"""Trusted, synthetic market-v2 inputs for independent OMS trials."""

import json
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

from backend.data.market_quotes import screen
from backend.data.outbox import SCOPE, digest
from backend.risk.dispatch import Attempt, Fence, Lease


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def instant(value):
    require(type(value) is str and value.endswith("Z"), "CLOCK_UNTRUSTED")
    dt = datetime.fromisoformat(value)
    require(dt.isoformat(timespec="milliseconds").replace("+00:00", "Z") == value,
            "CLOCK_UNTRUSTED")
    return dt


def elapsed(start, now):
    return instant(now) - instant(start) >= timedelta(milliseconds=30000)


def identifier(value):
    return type(value) is str and value.isascii() and 0 < len(value) <= 96 and value.strip() == value


def positive(value):
    return type(value) is int and value > 0


@dataclass(frozen=True)
class Request:
    route: str
    intent_id: str
    key: str
    expires_at: str
    quote: bytes

    def body(self):
        require(self.route in ("US-S", "HK-S") and type(self.quote) is bytes
                and identifier(self.intent_id) and identifier(self.key), "INVALID_INTENT")
        instant(self.expires_at)
        return dict(environment=SCOPE[0], account_id=SCOPE[1], route=self.route,
                    intent_id=self.intent_id, key=self.key, expires_at=self.expires_at,
                    quote=self.quote.decode(), order_type="LIMIT", tif="DAY")


@dataclass(frozen=True)
class Approval:
    """From the independent trial plan. Never deserialize it from a Request."""
    issuer: str
    intent_hash: str
    decision_id: str
    authorization_id: str
    reservation_id: str
    valid_from: str
    expires_at: str
    risk_version: int
    currency: str
    amount_minor: int
    cash_minor: int
    generation: str


@dataclass(frozen=True)
class Observation:
    approval: Approval
    now: str
    passed: bool
    revoked: bool
    live_enabled: bool
    allow_options: bool


def validate(request, observation):
    require(type(observation) is Observation and observation.passed is True
            and observation.revoked is False and observation.live_enabled is False
            and observation.allow_options is False, "RISK_BLOCKED")
    a = observation.approval
    require(type(a) is Approval and a.issuer == "SYNTHETIC_RISK"
            and positive(a.risk_version) and a.intent_hash == digest(request.body())
            and all(identifier(x) for x in (a.decision_id, a.authorization_id,
                                            a.reservation_id, a.generation))
            and len({a.decision_id, a.authorization_id, a.reservation_id, request.intent_id}) == 4,
            "APPROVAL_MISMATCH")
    require(instant(a.valid_from) <= instant(observation.now) < instant(a.expires_at)
            <= instant(request.expires_at), "AUTH_EXPIRED")
    quote = screen(request.route, observation.now, request.quote)
    snap = json.loads(quote.raw)["snapshot"]
    require(quote.contract_status == "CONTRACT_VALID" and snap["side"] == "BUY"
            and quote.currency == a.currency and positive(a.cash_minor)
            and positive(a.amount_minor) and a.amount_minor == snap["price_minor"] * snap["qty"]
            and a.amount_minor <= a.cash_minor, "RESERVATION_MISMATCH")
    return dict(request=request.body(), approval=asdict(a), qty=snap["qty"],
                limit=snap["price_minor"], binding=snap["binding"], trace_id=snap["trace_id"])


def check_lease(lease, now):
    require(type(lease) is Lease and identifier(lease.holder) and positive(lease.epoch)
            and instant(now) < instant(lease.expires_at), "LEASE_INVALID")


def recheck(stage, request, observation, original, fence: Fence, presented):
    """Check the locked observations again at each boundary, including inside H3."""
    require(fence.terminal_empty is True, "UNPROVEN_TERMINAL")
    current = validate(request, observation)
    require(digest(current) == fence.original_hash == digest(original), "BINDING_CHANGED")
    check_lease(fence.lease, observation.now)
    if stage == "T2":
        require(fence.state == "READY" and fence.unattempted is True
                and fence.attempt is fence.attempt_hash is fence.consumed_by is None
                and type(presented) is Lease and positive(presented.epoch)
                and presented == fence.lease, "LEASE_INVALID")
    else:
        require(stage in ("CALL", "H3") and fence.state == "ATTEMPTED"
                and type(presented) is Attempt and presented == fence.attempt
                and digest(asdict(presented)) == fence.attempt_hash
                and presented.binding_hash == fence.original_hash
                and presented.lease == fence.lease and presented.attempt_id == fence.consumed_by
                and presented.claimed_at <= observation.now, "ATTEMPT_MISMATCH")
