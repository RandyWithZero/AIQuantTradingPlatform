"""Immutable inputs from the trusted synthetic T1/T2 and risk adapters."""

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

from backend.core.contracts import SCOPE, SOURCE, cents, decode, digest

DOMAIN = (*SCOPE, SOURCE, "sim1")
GENERATION = "journal-1"
START = datetime.fromisoformat("2026-01-05T14:30:00.000Z")
POLICY_HASH = "34831f2d3bd9369b6fbd0538b5bf1da00f4318fdbc7d96559e6a2c8cd7318ac6"


def require(ok, code="CONTEXT_MISMATCH"):
    if not ok:
        raise ValueError(code)


def integer(value, minimum=0):
    return type(value) is int and value >= minimum


def timestamp(ms):
    require(integer(ms) and ms < 86_400_000, "CLOCK_UNTRUSTED")
    return (START + timedelta(milliseconds=ms)).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@dataclass(frozen=True)
class Config:
    environment: str
    account: str
    source: str
    adapter: str
    live_enabled: bool
    allow_options: bool
    # Explicit local instrument directory, independent of the signal/quote.
    instrument_id: str
    venue: str
    currency: str
    tick_cents: int

    def check(self):
        require((self.environment, self.account) == SCOPE and self.source == "synthetic"
                and self.adapter == "in_process" and self.live_enabled is False
                and self.allow_options is False and self.instrument_id == "SYNTH"
                and self.venue == SOURCE and self.currency == "USD"
                and integer(self.tick_cents, 1) and self.tick_cents == 1, "CONFIG_UNSAFE")


@dataclass(frozen=True)
class Grant:
    issuer: str
    decision_event: str
    decision_hash: str
    authorization_id: str
    valid_from: int
    expires: int
    risk_version: int


@dataclass(frozen=True)
class Attempt:
    scope: tuple
    ref: str
    key: str
    order_hash: str
    decision_id: str
    reservation_id: str
    grant: Grant
    attempt_id: str
    owner: str
    epoch: int
    lease_end: int


@dataclass(frozen=True)
class Origin:
    """Original bytes and independently retained fingerprints, never from submit()."""

    signal: bytes
    intent: bytes
    decision: bytes
    attempt: Attempt
    grant_digest: str
    attempt_digest: str
    generation: str

    def bind(self):
        t = self.attempt
        require(type(t) is Attempt and type(t.grant) is Grant and t.scope == DOMAIN
                and self.generation == GENERATION and integer(t.epoch, 1)
                and integer(t.lease_end, 1) and type(t.owner) is str and t.owner.strip()
                and type(t.attempt_id) is str and t.attempt_id.strip())
        g = t.grant
        require(g.issuer == "synthetic-risk" and integer(g.risk_version, 1)
                and integer(g.valid_from) and integer(g.expires, 1)
                and g.valid_from < g.expires and digest(asdict(g)) == self.grant_digest
                and digest(asdict(t)) == self.attempt_digest)
        require(all(type(raw) is bytes for raw in (self.signal, self.intent, self.decision)))
        signal = decode(self.signal, "Signal")
        intent = decode(self.intent, "OrderIntent")
        decision = decode(self.decision, "RiskDecision")
        s, p, r = signal["payload"], intent["payload"], decision["payload"]
        body = p.copy()
        claimed = body.pop("intent_hash")
        require(claimed == t.order_hash == r["intent_hash"] == digest(
            dict(environment=SCOPE[0], account_id=SCOPE[1], payload=body)), "HASH_MISMATCH")
        require(len({e["event_id"] for e in (signal, intent, decision)}) == 3
                and signal["correlation_id"] == intent["correlation_id"] == decision["correlation_id"]
                and signal["event_id"] == intent["causation_id"]
                and intent["event_id"] == decision["causation_id"]
                and s["target_qty"] == p["qty"]  # zero opening position and no other orders
                and s["as_of"] <= signal["occurred_at"] <= intent["occurred_at"]
                <= r["evaluated_at"] <= decision["occurred_at"] < r["expires_at"]
                <= min(p["expires_at"], timestamp(g.expires))
                and signal["recorded_at"] <= intent["recorded_at"] <= decision["recorded_at"]
                and all(p[k] == s[k] for k in ("signal_id", "strategy_run_id", "strategy_version",
                                                "source_data_hash", "evidence_snapshot", "instrument_id"))
                and t.ref == p["intent_id"] == r["intent_id"] and t.key == p["idempotency_key"]
                and r["allowed"] is True and t.decision_id == r["decision_id"]
                and g.decision_event == decision["event_id"] and g.decision_hash == digest(decision)
                and g.authorization_id == r["authorization_id"] and t.reservation_id == r["reservation_id"]
                and r["policy_version"] == "sim-v1" and r["policy_hash"] == POLICY_HASH
                and r["max_qty"] == p["qty"] and r["max_notional"] == r["reserved_amount"]
                and cents(r["reserved_amount"]) == int(p["qty"]) * cents(p["limit_price"]) <= 100_000,
                "REFERENCE_MISMATCH")
        return intent, decision


@dataclass(frozen=True)
class Local:
    """Locked OMS observations. Empty tuples mean read and empty. None never does."""

    generation: str
    attempts: tuple
    consumed_by: str
    issued: Grant
    reservation_id: str
    reserved_usd: str
    pending: tuple
    outbox: tuple
    orders: tuple
    mapped: tuple
    history_verified: bool  # includes inbox, receipts, aliases, confirmations, ledger and releases

    def check(self, origin, decision, accepted):
        t = origin.attempt
        require(self.generation == origin.generation and self.attempts == (t,)
                and digest(asdict(self.attempts[0])) == origin.attempt_digest
                and self.issued == t.grant and digest(asdict(self.issued)) == origin.grant_digest
                and self.consumed_by == t.attempt_id and self.history_verified is True
                and self.pending == () and self.outbox == (t.ref,)
                and self.reservation_id == t.reservation_id
                and self.reserved_usd == decision["payload"]["reserved_amount"]
                and self.orders in ((), (t.ref,)) and self.mapped in ((), self.orders)
                and (accepted or self.orders == ()))


@dataclass(frozen=True)
class Review:
    """Current synthetic observations. Times are integer milliseconds from START."""

    now: int
    owner: str
    epoch: int
    lease_end: int
    risk_version: int
    policy_hash: str
    reviewed_attempt: str
    quote_at: int
    positions_at: int
    clock_skew: int
    connected: bool
    healthy: bool
    entitled: bool
    delayed: bool
    revoked: bool
    stopped: bool
    frozen: bool
    unknown_since: int | None
    limits_ok: bool

    def valid_for(self, origin, decision):
        t, r = origin.attempt, decision["payload"]
        now = timestamp(self.now)
        return (self.owner == t.owner and integer(self.epoch, 1) and self.epoch == t.epoch
                and integer(self.lease_end) and self.lease_end == t.lease_end
                and integer(self.risk_version, 1) and self.risk_version == t.grant.risk_version
                and self.policy_hash == r["policy_hash"] and self.reviewed_attempt == origin.attempt_digest
                and t.grant.valid_from <= self.now < min(t.grant.expires, t.lease_end)
                and decision["recorded_at"] <= now < r["expires_at"]
                and type(self.clock_skew) is int and self.clock_skew == 0
                and all(type(at) is int and 0 <= self.now - at < 5000
                        for at in (self.quote_at, self.positions_at))
                and self.healthy is self.connected is self.entitled is self.limits_ok is True
                and self.delayed is self.revoked is self.stopped is self.frozen is False
                and self.unknown_since is None)
