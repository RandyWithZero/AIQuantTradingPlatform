"""Immutable synthetic evidence for the account coordinator. No I/O or consumption."""

from dataclasses import asdict, dataclass
from uuid import uuid4

from backend.data.outbox import SCOPE, digest
from backend.oms import market as oms
from backend.oms.proof import Terminal
from backend.risk.dispatch import Attempt, Fence, Lease
from backend.risk.model import Exposure, Mandate
from backend.simulator.markets.evidence import Grant, Order, Review

from .checks import Request, identifier, instant, require


@dataclass(frozen=True)
class Submission:
    risk: Request
    request: oms.Request
    order: Order


@dataclass(frozen=True)
class Source:
    name: str
    instance: str
    generation: str


@dataclass(frozen=True)
class Issuance:
    version: str
    scope: tuple[str, str]
    route: str
    key: str
    trace_id: str
    market_ref: str
    snapshot_id: str
    quote_hash: str
    request_hash: str
    order_hash: str
    portfolio_hash: str
    mandate: Mandate
    source: Source
    hold: Exposure
    approval: oms.Approval  # intent_hash binds the independent OMS body
    original_hash: str  # OMS validate() result

    def digest(self):
        return digest(asdict(self))


@dataclass(frozen=True)
class Locked:
    """Fresh same-transaction reads. Empty indexes mean proven absence, never unknown."""
    scope: tuple[str, str]
    locked: bool
    history_verified: bool
    now: str
    source: Source
    by_key: tuple[str, ...]  # committed Issuance digests
    by_id: tuple[str, ...]
    reservations: tuple[tuple[str, int], ...]  # complete issuer book (digest, remaining minor)
    fence: Fence | None
    terminal: Terminal | None
    ticket_hash: str | None  # actual OMS ticket at CALL and source ticket at H3
    grant: Grant | None  # actual source grant at H3


@dataclass(frozen=True)
class Clearance:
    observation: oms.Observation
    grant: Grant | None = None
    review: Review | None = None


def bind(route, submission, sample):
    req, request, order = submission.risk, submission.request, submission.order
    require(type(request) is oms.Request and type(order) is Order
            and request == oms.Request(route, req.intent_id, req.key, req.expires_at, req.raw)
            and order == Order(req.intent_id, route, req.raw, sample["qty"], sample["lots"],
                               sample["price_minor"]), "INTENT_CONFLICT")
    return digest(request.body()), order.digest()


def _sign(ctx, submission, sample, quote, fingerprint, hashes, source, hold):
    request = submission.request
    intent_hash, order_hash = hashes
    approval = oms.Approval(
        "SYNTHETIC_RISK", intent_hash, str(uuid4()), str(uuid4()), hold.reservation_id,
        ctx.now, min(ctx.mandate.expires_at, request.expires_at), ctx.risk_version,
        quote.currency, hold.reserved_cents, ctx.portfolio.cash_cents, source.generation,
    )
    observation = _observe(ctx, approval)
    original = oms.validate(request, observation)
    issued = Issuance(
        "1.0.0", SCOPE, request.route, request.key, sample["trace_id"],
        sample["stages"]["RiskDecision"], quote.snapshot_id, submission.risk.quote_hash,
        fingerprint, order_hash, digest(asdict(ctx.portfolio)), ctx.mandate, source, hold,
        approval, digest(original),
    )
    return issued, Clearance(observation)


def _observe(ctx, approval):
    # Only called after the independent policy, market and portfolio checks.
    boundary = ctx.session.boundary
    return oms.Observation(approval, ctx.now, True, ctx.revoked,
                           boundary.live_enabled, boundary.allow_options)


class _SupersededLease(Exception):
    """Reject only this late caller. The verified READY still belongs to another epoch."""


def _dispatch_check(stage, ctx, submitted, issued, view, presented):
    """Verify both source evidence and Relay's committed fence, including the actual ticket."""
    fence, terminal, source = view.fence, view.terminal, issued.source
    approval, ref = issued.approval, issued.hold.intent_id
    require(type(terminal) is Terminal
            and terminal.empty_for(source.instance, source.generation, ref), "UNPROVEN_TERMINAL")
    require(type(fence) is Fence and fence.locked is fence.history_verified is True
            and fence.scope == SCOPE and fence.issuer == approval.issuer
            and fence.work == (ref, ref, approval.authorization_id, approval.reservation_id)
            and fence.original_hash == issued.original_hash, "BINDING_CHANGED")
    lease = fence.lease
    oms.check_lease(lease, ctx.now)
    observation = _observe(ctx, approval)
    original = oms.validate(submitted.request, observation)
    # A stale caller can arrive before the new owner. No clearance is created
    # here, and an ambiguous lease or incomplete READY still fences the order.
    if (stage == "T2" and type(presented) is Lease and type(presented.epoch) is int
            and 0 < presented.epoch < lease.epoch
            and identifier(presented.holder) and presented.holder == ctx.session.principal
            and identifier(lease.holder)
            and fence.state == "READY" and fence.unattempted is True
            and fence.attempt is fence.attempt_hash is fence.consumed_by is None
            and view.ticket_hash is view.grant is None and fence.terminal_empty is True
            and digest(original) == fence.original_hash):
        instant(presented.expires_at)  # The previous epoch may already have expired.
        raise _SupersededLease
    require(stage == "H3" or lease.holder == ctx.session.principal, "LEASE_INVALID")
    oms.recheck(stage, submitted.request, observation, original, fence, presented)
    if stage == "T2":
        require(view.ticket_hash is view.grant is None, "UNEXPECTED_ATTEMPT")
        return Clearance(observation)

    attempt = fence.attempt
    require(type(attempt) is Attempt and identifier(attempt.attempt_id)
            and fence.unattempted is False and type(attempt.lease) is Lease
            and type(presented.lease) is Lease
            and digest(asdict(attempt)) == fence.attempt_hash
            and digest(asdict(attempt.lease)) == digest(asdict(lease))
            and instant(approval.valid_from) <= instant(attempt.claimed_at) <= instant(ctx.now),
            "ATTEMPT_MISMATCH")
    ticket = dict(environment=SCOPE[0], account_id=SCOPE[1], route=issued.route,
                  intent_id=ref, ref=ref, authorization_id=approval.authorization_id,
                  reservation_id=approval.reservation_id, binding_hash=issued.original_hash,
                  attempt=asdict(attempt), instance=source.instance, generation=source.generation)
    require(view.ticket_hash == digest(ticket), "TICKET_MISMATCH")
    grant = Grant("synthetic-risk", issued.order_hash, approval.authorization_id,
                  attempt.attempt_id, approval.reservation_id, lease.holder, lease.epoch,
                  approval.risk_version, approval.valid_from, approval.expires_at, lease.expires_at)
    grant.check(submitted.order)
    if stage == "H3":
        require(type(view.grant) is Grant and view.grant.digest() == grant.digest(), "GRANT_INVALID")
    else:
        require(view.grant is None, "UNEXPECTED_GRANT")
    review = Review(ctx.now, grant.digest(), lease.epoch, ctx.risk_version,
                    fence.consumed_by == attempt.attempt_id, True, True, ctx.entitled,
                    ctx.healthy, ctx.revoked, ctx.frozen, ctx.kill_switch)
    review.check(grant)
    return Clearance(observation, grant, review)
