"""Independent SIM-03 reads. None of these objects comes from the submit payload."""

from dataclasses import asdict, dataclass
from hashlib import sha256

from backend.data.outbox import digest
from backend.oms.market import (Observation, Request, check_lease, identifier, instant,
                                positive, validate)
from backend.risk.dispatch import Attempt, Lease
from backend.simulator.proof import record

from .evidence import DOMAIN, Config, Grant, Order, Review, require


@dataclass(frozen=True)
class Binding:
    config: Config
    order: Order
    request: Request
    fault: str | None = None

    def check(self):
        require(type(self.config) is Config, "CONFIG_UNSAFE")
        self.config.check()
        o, r = self.order, self.request
        require(type(o) is Order and type(r) is Request and o.route == r.route == self.config.route
                and o.ref == r.intent_id and o.raw == r.quote, "ORDER_MISMATCH")
        require(self.fault in (None, "LOSE_ACK", "REJECT"), "INVALID_FAULT")
        o.digest()
        r.body()

    def hashes(self):
        r = self.request
        quote = sha256(r.quote).hexdigest()
        risk = digest([r.key, r.intent_id, "run", "v2", r.expires_at, quote, quote])
        return dict(quote=quote, risk=risk, oms=digest(r.body()), order=self.order.digest())


@dataclass(frozen=True)
class Handoff:
    """Read by reference after the real H3, with both account and source locked.

    origin, work, attempt and consumption are committed OMS facts (including
    attempt.value/hash/instance). State is the current account control row.
    The issuer independently supplies the other four fields.
    """
    origin: dict
    work: dict
    attempt: dict
    consumption: dict
    state: dict
    observation: Observation
    hashes: dict
    grant: Grant
    review: Review


def mark(rows, stage, facts):
    rows.append(record(len(rows) + 1, "MARKER", stage + "-" + digest(facts), None))


def check_handoff(binding, ticket, proof, now, rows):
    """Extend the staged prefix only as each check succeeds. Never read an ACK here."""
    require(type(proof) is Handoff and type(proof.grant) is Grant
            and type(proof.review) is Review, "EVIDENCE_MISSING")
    request, order = binding.request, binding.order
    original = validate(request, proof.observation)
    approval = proof.observation.approval
    require(digest(original) == digest(proof.origin) and digest(binding.hashes()) == digest(proof.hashes)
            and approval.generation == ticket["generation"], "ORIGIN_MISMATCH")
    mark(rows, "ORIGIN", [original, proof.hashes])

    work = dict(environment=DOMAIN[0], account_id=DOMAIN[1], route=request.route,
                intent_id=request.intent_id, ref=order.ref, authorization_id=approval.authorization_id,
                reservation_id=approval.reservation_id, binding_hash=digest(original))
    row = proof.attempt
    value = row["value"]
    lease = Lease(**value["lease"])
    attempt = Attempt(**dict(value, lease=lease))
    expected = dict(work, attempt=asdict(attempt), instance=row["instance"],
                    generation=approval.generation)
    require(digest(work) == digest(proof.work) and digest(ticket) == digest(expected)
            and identifier(attempt.attempt_id) and attempt.binding_hash == work["binding_hash"]
            and digest(value) == row["hash"] and positive(lease.epoch), "ATTEMPT_MISMATCH")
    mark(rows, "ATTEMPT", [work, row])

    state = proof.state
    check_lease(lease, now)
    require(instant(approval.valid_from) <= instant(attempt.claimed_at) <= instant(now)
            and instant(state["last_time"]) <= instant(now)
            and state["status"] == "ATTEMPTED" and state["frozen"] is False
            and state["since"] is None and positive(state["reserved"])
            and state["reserved"] == approval.amount_minor
            and digest(state["lease"]) == digest(asdict(lease))
            and digest(proof.consumption) == digest(dict(authorization_id=approval.authorization_id,
                                                        consumed_by=attempt.attempt_id)),
            "CONSUMPTION_MISMATCH")
    mark(rows, "CONSUMED", [state, proof.consumption])

    grant = proof.grant
    grant.check(order)
    expected_grant = Grant("synthetic-risk", order.digest(), approval.authorization_id,
                           attempt.attempt_id, approval.reservation_id, lease.holder, lease.epoch,
                           approval.risk_version, approval.valid_from, approval.expires_at,
                           lease.expires_at)
    require(grant == expected_grant, "GRANT_MISMATCH")
    mark(rows, "GRANT", asdict(grant))

    proof.review.check(grant)
    require(now == proof.observation.now == proof.review.now, "CLOCK_MISMATCH")
    order.screen_at(binding.config.route, now)
    mark(rows, "REVIEW", [asdict(proof.observation), asdict(proof.review)])
