"""Trusted synthetic fixtures only. All failures must leave a closed dispatch path."""
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal

import pytest

from simulator import Model, ORDER, REF, scenario
from test_vectors import CHAIN, OPTION, intent_hash, preview_errors, read


def empty(b):
    assert not (b.intents or b.pending or b.attempts or b.grant or b.consumed_by
                or b.calls or b.orders or b.fills or b.reserved or b.shares)
    assert b.cash == 1000 and not b.claim_attempt(REF, 1)


@pytest.mark.parametrize("field,value", [
    ("environment", "PAPER"), ("account_id", "B"), ("policy_hash", "f" * 64),
    ("intent_id", CHAIN[0]["event_id"]), ("intent_hash", "0" * 64),
    ("expires_at", CHAIN[2]["occurred_at"]), ("reserved_amount", "1.00"),
    ("max_notional", "1.00"), ("max_qty", "1"), ("authorization_id", REF),
    ("decision_id", REF), ("event_id", REF), ("reservation_id", REF),
    ("snapshot_id", "other"), ("causation_id", REF), ("policy_version", "v2"),
])
def test_unissued_decision(field, value):
    b = Model()
    target = b.decision if field in b.decision else b.decision["payload"]
    target[field] = value
    assert b.receive(ORDER) == "DENIED"
    empty(b)


def test_denied_projection_and_unapproved_variant():
    b = Model()
    b.decision = read("examples/denied")
    assert b.receive(ORDER) == "DENIED"
    empty(b)
    b = Model()
    assert b.receive(scenario("11")[1]["payload"]) == "DENIED"
    empty(b)
    with pytest.raises(RuntimeError, match="H1"):
        b.receive(ORDER, abort=True)
    empty(b)


def claimed():
    b = Model()
    assert b.receive(ORDER) == "NEW" and b.claim_attempt(REF, 1)
    return b


@pytest.mark.parametrize("field,value", [
    ("issuer", "preview"), ("decision_event", REF), ("decision_hash", "0" * 64),
    ("authorization_id", REF), ("valid_from", 1), ("expires", 0), ("risk_version", 0),
])
def test_untrusted_or_expired_grant(field, value):
    b = Model()
    b.receive(ORDER)
    b.grant = replace(b.grant, **{field: value})
    assert not b.claim_attempt(REF, 1)
    assert not b.consumed_by and not b.calls and not b.orders


@pytest.mark.parametrize("field,value", [
    ("scope", ("SIMULATOR", "B", "LOCAL_SIM", "sim1")), ("order_hash", "0" * 64),
    ("key", "other"), ("decision_id", REF), ("reservation_id", REF), ("grant", None),
    ("attempt_id", "attempt2"), ("owner", "worker2"), ("epoch", 2), ("lease_end", 90001),
])
def test_ticket_must_match_exactly(field, value):
    b = claimed()
    ticket = replace(b.attempt, **{field: value})
    assert not b.seal(ticket, authorized=True)
    assert b.gateway(REF, 1, ticket) == "STALE_FENCE"
    assert (b.calls, len(b.orders), b.reserved) == (1, 0, 100)


def test_old_attempt_cannot_be_relabelled_as_new_owner():
    old = claimed()
    old.epoch = 2
    fresh = Model()
    fresh.receive(ORDER)
    fresh.epoch = 2
    assert not old.claim_attempt(REF, 2) and fresh.claim_attempt(REF, 2)
    assert old.attempt != fresh.attempt
    assert old.gateway(REF, 2, fresh.attempt) == "STALE_FENCE"
    assert fresh.gateway(REF, 2, fresh.attempt) == "RECORDED"
    assert not old.orders and len(fresh.orders) == 1


@pytest.mark.parametrize("fault", [
    dict(epoch=2), dict(owner="worker2"), dict(consumed_by="other"), dict(grant=None),
    dict(revoked=True), dict(enabled=False), dict(connected=False), dict(killed=True),
    dict(risk_version=3), dict(now=4000), dict(positions_at=-5000), dict(positions_at=1),
    dict(quote_at=1), dict(quote_at=None), dict(positions_at=None), dict(delayed=True),
    dict(clock_skew=1), dict(entitled=False), dict(now=-1), dict(reserved=1),
])
@pytest.mark.parametrize("phase,counts", [("preflight", (0, 0)), ("inflight", (1, 0)),
                                          ("after", (1, 1))])
def test_invalidation_window(fault, phase, counts):
    b = claimed()
    ticket = b.attempt
    if phase == "after":
        assert b.dispatch(ticket) == "RECORDED"
    vars(b).update(fault)
    if phase == "inflight":
        assert b.gateway(REF, 1, ticket) == "STALE_FENCE"
    elif phase == "preflight":
        assert b.dispatch(ticket) == "UNKNOWN"
    assert (b.calls, len(b.orders)) == counts
    assert not b.claim_attempt(REF, b.epoch)
    if phase != "after":
        assert b.frozen and not b.outcome
        assert b.reserved == fault.get("reserved", 100)


@pytest.mark.parametrize("now,ok", [(-1, False), (0, True), (3999, True), (4000, False)])
def test_time_before_issuance(now, ok):
    b = Model()
    b.now = now
    assert (b.receive(ORDER) == "NEW") == ok
    if not ok:
        empty(b)


@pytest.mark.parametrize("expiry", ["decision", "grant_and_intent", "lease"])
@pytest.mark.parametrize("delta", [-1, 0, 1])
def test_expiration_at_acceptance(expiry, delta):
    fixture = scenario()
    if expiry == "decision":
        fixture[2]["payload"]["expires_at"] = "2026-01-05T14:30:01.000Z"
    b = Model(fixture)
    if expiry == "lease":
        b.lease_end = 1000
    assert b.receive(ORDER) == "NEW" and b.claim_attempt(REF, 1)
    b.now = (60000 if expiry == "grant_and_intent" else 1000) + delta
    b.quote_at = b.positions_at = b.now
    assert (b.dispatch(b.attempt) == "RECORDED") == (delta < 0)


def test_seal_and_acceptance_are_exclusive_across_restart():
    for accepted in (False, True):
        b = claimed()
        ticket = b.attempt
        assert not b.seal(ticket, authorized=False)
        if accepted:
            assert b.dispatch(ticket) == "RECORDED"
        assert b.seal(ticket, authorized=True) is not accepted
        restarted = deepcopy(b)
        assert not restarted.seal(ticket, authorized=True)
        assert restarted.gateway(REF, 1, ticket) == (
            "DUPLICATE" if accepted else "SEALED_UNACCEPTED")
        assert len(restarted.orders) == int(accepted) and restarted.reserved == 100


M, D, X, O = ("OPTION_MULTIPLIER_INVALID", "OPTION_DELIVERABLE_INVALID",
              "SCHEMA_INVALID", "OPTIONS_DISABLED")
ADJUSTED = dict(OPTION, qty="3", premium="1.25", multiplier="37",
                deliverable=dict(OPTION["deliverable"], qty="75"))


@pytest.mark.parametrize("value,errors", [
    (ADJUSTED, [O]), (dict(OPTION, qty_unit="SHARE"), [X]), (dict(OPTION, currency="HKD"), [X]),
    (dict(OPTION, multiplier=None, deliverable={}), [M, D]),
    (dict(OPTION, multiplier="0", deliverable={}, qty_unit="SHARE"), [M, D, X]),
    (dict(OPTION, deliverable=dict(OPTION["deliverable"], qty_unit="CONTRACT")), [D]),
    (dict(ADJUSTED, intent_id=REF, idempotency_key="key"), [X]),
    (dict(OPTION, authorization_id=REF), [X]),
    ({k: v for k, v in OPTION.items() if k not in ("multiplier", "deliverable")}, [M, D]),
])
def test_option_precedence_and_replay(value, errors):
    assert preview_errors(value) == errors
    assert preview_errors(value, account="B", version="0") == ["ACCOUNT_MISMATCH"]
    assert preview_errors(value, version="0") == ["VERSION_UNSUPPORTED"]
    b = Model()
    for _ in range(2):
        assert b.receive(value) == errors[0]
        empty(b)


def test_no_option_projection_or_residual_claim():
    assert int(ADJUSTED["qty"]) * Decimal(ADJUSTED["premium"]) * int(ADJUSTED["multiplier"]) == Decimal("138.75")
    assert int(ADJUSTED["qty"]) * int(ADJUSTED["deliverable"]["qty"]) == 225
    for fields in ({"security_type": "OPTION"}, ADJUSTED):
        b = Model()
        event = dict(b.intent, payload={**ORDER, **fields})
        event["payload"]["intent_hash"] = intent_hash(event)
        b.decision["payload"]["intent_hash"] = event["payload"]["intent_hash"]
        for _ in range(2):
            assert b.receive(event["payload"]) != "NEW"
            empty(b)


@pytest.mark.parametrize("window", [(1, 60000), (0, 59999), (0, 0)])
def test_grant_must_already_apply_and_cover_decision(window):
    b = Model(grant_window=window)
    assert b.receive(ORDER) == "DENIED"
    empty(b)


def test_transient_stop_invalidates_existing_attempt():
    b = claimed()
    b.killed = True
    b.risk_version += 1
    b.killed = False
    b.risk_version += 1
    assert b.gateway(REF, 1, b.attempt) == "STALE_FENCE"
    assert not b.orders and b.reserved == 100


def test_exception_in_preview_cannot_publish_pending_state(monkeypatch):
    b = Model()

    def fail(_):
        raise RuntimeError("preview interrupted")

    with monkeypatch.context() as patch:
        patch.setattr("simulator.preview_errors", fail)
        with pytest.raises(RuntimeError, match="preview interrupted"):
            b.receive(dict(ADJUSTED, intent_id=REF, idempotency_key="key"))
    empty(b)
    assert b.receive(ADJUSTED) == O
    empty(b)


def test_revocation_before_claim_stops_ready_once():
    b = Model()
    assert b.receive(ORDER) == "NEW"
    b.revoked = True
    b.risk_version += 1
    assert not b.claim_attempt(REF, 1)
    b.revoked = False
    assert b.receive(ORDER) == "REPLAY" and not b.claim_attempt(REF, 1)
    assert len(b.releases) == 1 and not b.reserved and not b.calls and not b.consumed_by


@pytest.mark.parametrize("now", [60000, 60001])
def test_h2_expired_before_attempt_releases_once(now):
    b = Model()
    assert b.receive(ORDER) == "NEW"
    b.now = b.quote_at = b.positions_at = now
    for _ in range(2):
        b = deepcopy(b)
        assert not b.claim_attempt(REF, 1)
        assert b.receive(ORDER) == "REPLAY"
        assert not b.pending and not b.outbox and b.reserved == 0
        assert not b.calls and not b.orders and not b.batches and not b.consumed_by
        assert not b.attempts and len(b.releases) == 1
        assert b.audit == [("EXPIRED_BEFORE_CLAIM", b.decision["payload"]["reservation_id"])]


@pytest.mark.parametrize("uncertain", [
    dict(clock_skew=1), dict(grant=None), dict(consumed_by="other"), dict(calls=1),
    dict(attempts={REF}), dict(allocations={}), dict(outbox=set()), dict(pending=set()),
    dict(attempts=None), dict(inbox=None), dict(outcome_at=7), dict(calls=None),
    dict(orders=None), dict(mapped=None), dict(fills=None), dict(releases=None),
    dict(outbox=None), dict(pending=None), dict(allocations=None), dict(batches=None),
])
def test_h2_no_release_without_complete_negative_evidence(uncertain):
    b = Model()
    b.receive(ORDER)
    b.now = b.quote_at = b.positions_at = 60001
    vars(b).update(uncertain)
    for _ in range(2):
        b = deepcopy(b)
        assert not b.claim_attempt(REF, 1)
        assert b.receive(ORDER) == "REPLAY"
        assert b.frozen and not b.releases and b.reserved == 100
        assert b.calls == uncertain.get("calls", 0) and not b.audit


@pytest.mark.parametrize("dispatch", [False, True])
def test_expiry_after_attempt_never_uses_ready_cleanup(dispatch):
    b = claimed()
    b.now = b.quote_at = b.positions_at = 60001
    if dispatch:
        assert b.dispatch(b.attempt) == "UNKNOWN"
    for _ in range(2):
        b = deepcopy(b)
        assert not b.claim_attempt(REF, 1)
        assert b.receive(ORDER) == "REPLAY"
        assert b.frozen and b.reserved == 100 and not b.releases
        assert b.consumed_by == b.attempt.attempt_id


@pytest.mark.parametrize("expired", [False, True])
@pytest.mark.parametrize("damage", [
    dict(frozen=None), dict(frozen=0), dict(unknown_since=0), dict(owner=None), dict(owner="  "),
])
def test_ready_needs_explicit_clearance_and_owner_even_for_expiry(expired, damage):
    b = Model()
    assert b.receive(ORDER) == "NEW"
    if expired:
        b.now = b.quote_at = b.positions_at = 60001
    vars(b).update(damage)
    for _ in range(2):
        b = deepcopy(b)
        assert not b.claim_attempt(REF, 1)
        assert b.frozen is True and b.reserved == 100 and b.pending == b.outbox == {REF}
        assert not b.calls and not b.orders and not b.releases and b.consumed_by is None


@pytest.mark.parametrize("phase", ["before-call", "inside-H3"])
@pytest.mark.parametrize("damage", [
    dict(frozen=None), dict(unknown_since=0), dict(owner=None), dict(grant_digest=None),
    dict(attempt_digest=None), dict(consumed_by="another"), dict(delivery_receipts=None),
    dict(callback_links=None), dict(audit=None), dict(watermark=13), dict(confirmations=None),
    dict(outbox=set()), dict(releases=None), dict(orders=None), dict(mapped=None),
    dict(attempts=None), dict(outcome_at=7), dict(orders={REF}), dict(inbox=None),
])
def test_two_dispatch_checks_preserve_claim_on_evidence_loss(phase, damage):
    b = claimed()
    ticket = b.attempt
    vars(b).update(damage)
    before = deepcopy(vars(b))
    if phase == "before-call":
        assert b.dispatch(ticket) == "UNKNOWN" and b.calls == 0
    else:
        assert b.gateway(REF, 1, ticket) == "STALE_FENCE" and b.calls == 1
    assert b.frozen and b.outcome is None and b.reserved == 100
    for field, value in before.items():
        if field not in ("frozen", "calls", "unknown_since"):
            assert vars(b)[field] == value, field
    again = deepcopy(b)
    assert not again.claim_attempt(REF, 1)
    assert again.dispatch(ticket) == "NO_DISPATCH" and again.calls == b.calls


@pytest.mark.parametrize("damage", [
    dict(attempts=None), dict(attempts=set()), dict(attempts={"other"}), dict(mapped=None),
    dict(orders=None), dict(orders={REF}), dict(mapped={REF}), dict(outcome_at=7),
    dict(consumed_by=None), dict(attempt_digest=None), dict(grant_digest=None),
    dict(outbox=set()), dict(confirmations=None), dict(releases=None),
])
def test_seal_rejects_incomplete_attempt_before_terminal_write(damage):
    b = claimed()
    vars(b).update(damage)
    for _ in range(2):
        b = deepcopy(b)
        before = deepcopy(vars(b))
        assert not b.seal(b.attempt, authorized=True)
        assert b.frozen and b.outcome is None and b.reserved == 100
        for field, value in before.items():
            if field not in ("frozen", "unknown_since"):
                assert vars(b)[field] == value, field


@pytest.mark.parametrize("mapped", [False, True])
@pytest.mark.parametrize("operation", ["seal", "accept"])
def test_unreadable_accepted_outcome_never_reopens_position(mapped, operation):
    b = claimed()
    assert b.dispatch(b.attempt) == "RECORDED"
    if mapped:
        b.mapped.add(REF)
    b.outcome = None
    if operation == "seal":
        assert not b.seal(b.attempt, authorized=True)
    else:
        assert b.gateway(REF, 1, b.attempt) == "STALE_FENCE"
    assert b.frozen and b.outcome is None and b.outcome_at == 7
    assert b.orders == {REF} and b.reserved == 100 and not b.releases


def test_authorized_seal_survives_loss_of_live_lease_and_prevents_late_acceptance():
    b = claimed()
    b.epoch += 1
    b.owner = "worker2"
    assert b.dispatch(b.attempt) == "UNKNOWN"
    assert b.seal(b.attempt, authorized=True)
    b = deepcopy(b)
    assert b.gateway(REF, 1, b.attempt) == "SEALED_UNACCEPTED"
    assert b.outcome_at == 2 and not b.orders and not b.releases and b.reserved == 100


@pytest.mark.parametrize("phase", ["before-call", "inside-H3"])
def test_unreadable_clock_after_claim_keeps_reservation(phase):
    b = claimed()
    b.now = None
    if phase == "before-call":
        assert b.dispatch(b.attempt) == "NEEDS_REVIEW" and b.calls == 0
    else:
        assert b.gateway(REF, 1, b.attempt) == "STALE_FENCE" and b.calls == 1
    assert b.frozen and not b.orders and b.reserved == 100 and not b.releases
    assert b.consumed_by == b.attempt.attempt_id and b.outcome is None
