"""Risk side of a locked dispatch check. Passing does not claim or send anything."""

from dataclasses import asdict, dataclass, replace

from backend.core.contracts import SCOPE, cents, decode, digest
from backend.data.outbox import validate_binding

from .gate import (_ID, _INVALID, _UUID, _access, _binding, _instant, _natural, _object,
                   _risk, _validate)
from .model import Exposure, Inputs, Plan, Session, Verdict


@dataclass(frozen=True)
class Lease:
    holder: str
    epoch: int
    expires_at: str


@dataclass(frozen=True)
class Attempt:
    attempt_id: str
    binding_hash: str
    lease: Lease
    claimed_at: str


@dataclass(frozen=True)
class Fence:
    """Trusted, independent reads in this transaction, never supplied by a message."""
    scope: tuple[str, str]
    issuer: str
    original_hash: str
    work: tuple[str, str, str, str]  # I, R, authorization_id, reservation_id
    lease: Lease
    locked: bool
    history_verified: bool
    terminal_empty: bool
    state: str
    attempt: Attempt | None
    attempt_hash: str | None
    consumed_by: str | None
    unattempted: bool


def _original(intent, ctx, plan, fence):
    if (type(plan) is not Plan or type(fence) is not Fence or fence.scope != SCOPE
            or fence.issuer != "RISK" or plan.verdict != Verdict(()) or plan.replay_id is not None
            or fence.locked is not True or fence.history_verified is not True or fence.terminal_empty is not True):
        return False
    decision = decode(plan.decision, "RiskDecision")
    issuance = _object(plan.issuance)
    risk, order = decision["payload"], intent["payload"]
    if risk["allowed"] is not True:
        return False
    validate_binding(intent, decision, issuance, ctx.now)
    qty, price = int(order["qty"]), cents(order["limit_price"])
    hold = Exposure(SCOPE, order["intent_id"], risk["reservation_id"], "SYNTH",
                    "USD", "READY", qty, price, qty * price)
    return (plan.reservation == hold and issuance["risk_version"] == ctx.risk_version
            and issuance["valid_from"] == ctx.mandate.valid_from
            and issuance["expires_at"] == ctx.mandate.expires_at
            and issuance["valid_from"] <= risk["evaluated_at"] <= ctx.now
            and fence.work == (order["intent_id"], order["intent_id"],
                               risk["authorization_id"], risk["reservation_id"])
            and fence.original_hash == plan.binding_hash
            == _binding(intent, ctx, decision, issuance, plan.reservation))


def _owner(stage, ctx, fence, presented, evaluated):
    lease = fence.lease
    if (type(lease) is not Lease or not _natural(lease.epoch, 1)
            or not _ID.fullmatch(lease.holder) or _instant(lease.expires_at) <= _instant(ctx.now)
            or (stage != "H3" and ctx.session.principal != lease.holder)):
        return False
    if stage == "T2":
        return (fence.state == "READY" and fence.unattempted is True
                and fence.attempt is fence.attempt_hash is fence.consumed_by is None
                and type(presented) is Lease and _natural(presented.epoch, 1) and presented == lease)
    a = fence.attempt
    return (fence.state == "ATTEMPTED" and fence.unattempted is False
            and type(a) is Attempt and type(presented) is Attempt and a == presented
            and _UUID.fullmatch(a.attempt_id) and a.attempt_id == fence.consumed_by
            and a.binding_hash == fence.original_hash and a.lease == lease and _natural(a.lease.epoch, 1)
            and digest(asdict(presented)) == digest(asdict(a)) == fence.attempt_hash
            and _instant(evaluated) <= _instant(a.claimed_at) <= _instant(ctx.now))


def recheck(stage: str, raw: bytes, ctx: Inputs, plan: Plan, fence: Fence,
            presented: Lease | Attempt) -> Verdict:
    """T2 before consumption, CALL just before dispatch, H3 inside acceptance."""
    if stage not in ("T2", "CALL", "H3"):
        return Verdict(("FORBIDDEN",))
    try:
        checked = _validate(raw, ctx, stage)
        if isinstance(checked, Verdict):
            return checked
        intent, target = checked
        if type(plan) is not Plan or type(plan.reservation) is not Exposure:
            return Verdict(("AUTH_SCOPE_MISMATCH",))
        own = replace(plan.reservation, state="READY" if stage == "T2" else "ATTEMPTED")
        verdict = _risk(ctx, intent, target, own)
        if not verdict.passed:
            return verdict
        if not _original(intent, ctx, plan, fence):
            return Verdict(("REFERENCE_MISMATCH",))
        evaluated = _object(plan.decision)["payload"]["evaluated_at"]
        if not _owner(stage, ctx, fence, presented, evaluated):
            return Verdict(("AUTH_SCOPE_MISMATCH",))
        return Verdict(())
    except _INVALID:
        return Verdict(("RISK_UNKNOWN",))


def existing_access(session: Session, operation: str, scope: tuple[str, str]) -> bool:
    """Separate ACL only. The caller must still authenticate the original order and evidence."""
    return (operation in ("CANCEL", "RECONCILE", "REPORT") and scope == SCOPE
            and _access(session, operation, {}) is None)
