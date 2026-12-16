import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from threading import Barrier, Lock

import pytest

from backend.core.contracts import SCOPE, digest
from backend.risk.dispatch import existing_access, recheck
from backend.risk.gate import plan_t1


@pytest.mark.parametrize("stage", ["T2", "CALL", "H3"])
def test_s01_gate_and_s22_invalidations(stage, dispatch):
    args = dispatch(stage)
    _, raw, ctx, plan, fence, presented = args
    assert recheck(*args).passed
    for changes, code in [
        ({"kill_switch": True}, "KILL_SWITCH"), ({"frozen": True}, "ACCOUNT_FROZEN"),
        ({"connected": False}, "HEALTH_UNKNOWN"), ({"healthy": None}, "HEALTH_UNKNOWN"),
        ({"quote": replace(ctx.quote, delayed=True)}, "QUOTE_DELAYED"),
        ({"entitled": False}, "ENTITLEMENT_MISSING"), ({"revoked": True}, "AUTH_EXPIRED"),
        ({"risk_version": 8}, "POLICY_MISMATCH"), ({"clock_skew_ms": 1}, "CLOCK_UNTRUSTED"),
        ({"portfolio": replace(ctx.portfolio, outstanding=())}, "RISK_UNKNOWN"),
        ({"portfolio": replace(ctx.portfolio, cash_cents=9999)}, "LIMIT_EXCEEDED"),
    ]:
        result = recheck(stage, raw, replace(ctx, **changes), plan, fence, presented)
        assert result.primary == code
    # Reconnected with a new authority version. No revival of the original issuance.
    recovered = replace(ctx, risk_version=8, mandate=replace(ctx.mandate, risk_version=8))
    assert not recheck(stage, raw, recovered, plan, fence, presented).passed
    assert ctx.portfolio.reserved_cents == 10000
    assert fence.consumed_by == (None if stage == "T2" else presented.attempt_id)


@pytest.mark.parametrize("stage", ["T2", "CALL", "H3"])
@pytest.mark.parametrize("ms,reason", [(4999, None), (5000, "QUOTE_STALE"), (5001, "QUOTE_STALE"),
                                       (30000, "AUTH_SCOPE_MISMATCH"), (60000, "AUTH_EXPIRED")])
def test_s15_s16_recheck(stage, ms, reason, dispatch):
    _, raw, ctx, plan, fence, presented = dispatch(stage)
    at = ctx.quote.as_of + timedelta(milliseconds=ms)
    now = at.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    quote = ctx.quote if ms < 30000 else replace(ctx.quote, as_of=at, received_at=at, available_at=at)
    ctx = replace(ctx, now=now, quote=quote, portfolio=replace(ctx.portfolio, as_of=now))
    assert recheck(stage, raw, ctx, plan, fence, presented).primary == reason


@pytest.mark.parametrize("stage", ["T2", "CALL", "H3"])
def test_original_and_ownership(stage, dispatch):
    _, raw, ctx, plan, fence, presented = dispatch(stage)
    for field, value in [
        ("original_hash", None), ("work", ()), ("scope", ("LIVE", "A")), ("issuer", "OTHER"),
        ("locked", None), ("terminal_empty", None), ("history_verified", False), ("state", "UNKNOWN"),
        ("unattempted", None), ("consumed_by", "other"), ("attempt_hash", "wrong"),
        ("lease", replace(fence.lease, epoch=True)), ("lease", replace(fence.lease, holder="other")),
    ]:
        altered = replace(fence, **{field: value})
        assert not recheck(stage, raw, ctx, plan, altered, presented).passed, field
    for partial in (None, plan.decision, plan.issuance, replace(plan, issuance=None),
                    replace(plan, decision=None), replace(plan, binding_hash=None)):
        assert not recheck(stage, raw, ctx, partial, fence, presented).passed
    assert not recheck(stage, raw, ctx, plan, None, presented).passed
    if stage != "T2":
        assert not recheck(stage, raw, ctx, plan, fence, None).passed
        a = replace(presented, attempt_id="00000000-0000-4000-8000-000000000022")
        assert not recheck(stage, raw, ctx, plan, replace(fence, attempt=a, consumed_by=a.attempt_id), a).passed
        stale = replace(fence, lease=replace(fence.lease, epoch=2))
        assert not recheck(stage, raw, ctx, plan, stale, presented).passed


def test_edited_grant_and_decision_are_not_original(dispatch):
    stage, raw, ctx, plan, fence, presented = dispatch("T2")
    dec = json.loads(plan.decision)
    dec["payload"]["snapshot_id"] = "other"
    issuance = dict(json.loads(plan.issuance), decision_hash=digest(dec))
    forged = replace(plan, decision=json.dumps(dec).encode(), issuance=json.dumps(issuance).encode())
    assert not recheck(stage, raw, ctx, forged, fence, presented).passed


@pytest.mark.parametrize("op", ["CANCEL", "REPORT", "RECONCILE"])
def test_independent_acl(op, dispatch):
    stage, raw, ctx, plan, fence, presented = dispatch("T2")
    ctx = replace(ctx, kill_switch=True, frozen=True, revoked=True, connected=False)
    assert not recheck(stage, raw, ctx, plan, fence, presented).passed
    session = replace(ctx.session, operation=op, role="LOCAL_SIM" if op == "REPORT" else "RECOVERY")
    assert existing_access(session, op, SCOPE)
    assert not existing_access(session, op, ("SIMULATOR", "B"))
    assert not existing_access(ctx.session, op, SCOPE)
    assert not existing_access(None, op, SCOPE)
    assert not existing_access(replace(session, boundary=replace(session.boundary, permitted=None)), op, SCOPE)


def test_two_contenders_under_synthetic_caller_lock(ctx, vectors, keys, intake):
    # Test adapter only. Each candidate alone fits. The second sees the committed hold.
    lock, barrier, holds = Lock(), Barrier(2), []

    def compete(n):
        event = json.loads(json.dumps(vectors[1]))
        payload = event["payload"]
        payload.pop("intent_hash")
        payload.update(intent_id=f"00000000-0000-4000-8000-{n:012}", idempotency_key=f"order-{n}")
        payload["intent_hash"] = digest(dict(environment="SIMULATOR", account_id="A", payload=payload))
        ids = replace(keys, reservation_id=f"00000000-0000-4000-8000-{n+10:012}",
                      authorization_id=f"00000000-0000-4000-8000-{n+20:012}")
        raw = json.dumps(event).encode()
        assert plan_t1(raw, ctx, intake, ids).verdict.passed
        barrier.wait(timeout=5)
        with lock:
            book = replace(ctx.portfolio, outstanding=tuple(holds),
                           reserved_cents=sum(r.reserved_cents for r in holds))
            result = plan_t1(raw, replace(ctx, portfolio=book), intake, ids)
            if result.verdict.passed:
                holds.append(result.reservation)
            return result.verdict.primary

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert set(pool.map(compete, (100, 101))) == {None, "LIMIT_EXCEEDED"}
    assert len(holds) == 1 and holds[0].reserved_cents == 10000


def test_t2_requires_current_lease_and_empty_attempt(dispatch):
    stage, raw, ctx, plan, fence, lease = dispatch("T2")
    for old in (None, replace(lease, epoch=True), replace(lease, holder="former"),
                replace(lease, expires_at=ctx.now)):
        assert not recheck(stage, raw, ctx, plan, fence, old).passed
    renewed = replace(fence, lease=replace(lease, epoch=2))
    assert not recheck(stage, raw, ctx, plan, renewed, lease).passed
    assert recheck(stage, raw, ctx, plan, renewed, renewed.lease).passed
    assert not recheck(stage, raw, ctx, plan, replace(fence, attempt=dispatch("CALL")[-1]), lease).passed


@pytest.mark.parametrize("stage", ["T2", "CALL", "H3"])
def test_changed_snapshot_and_mandate(stage, dispatch):
    _, raw, ctx, plan, fence, token = dispatch(stage)
    own = ctx.portfolio.outstanding[0]
    for change in ({"reservation_id": "00000000-0000-4000-8000-000000000055"}, {"currency": "HKD"}, {"state": "UNKNOWN"},
                   {"shares": 9}, {"reserved_cents": 9999}):
        p = replace(ctx.portfolio, outstanding=(replace(own, **change),))
        assert not recheck(stage, raw, replace(ctx, portfolio=p), plan, fence, token).passed
    m = replace(ctx.mandate, expires_at="2026-01-05T15:30:00.000Z")
    assert not recheck(stage, raw, replace(ctx, mandate=m), plan, fence, token).passed
