import json
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from backend.core.contracts import SCOPE, Acceptance, Order, decode, digest
from backend.data.outbox import validate_binding
from backend.risk.gate import plan_t1, preview
from backend.risk.model import Exposure, Intake, Plan, Verdict


def wire(obj):
    return json.dumps(obj).encode()


def deny(plan, code):
    assert not plan.verdict.passed and plan.verdict.primary == code
    assert plan.issuance is plan.reservation is plan.binding_hash is None
    if plan.decision:
        risk = decode(plan.decision, "RiskDecision")["payload"]
        assert risk["allowed"] is False and risk["reason_codes"] == list(plan.verdict.reasons)


def test_s01_t1_data_and_core_binding(raw, ctx, as_preview, intake, keys, vectors, qa):
    assert qa["initial_state"]["cash"] == "1000.00" and qa["intent"]["quantity"] == "10"
    assert preview(raw, as_preview(ctx)) == Verdict(())
    assert not preview(raw, ctx).passed
    plan = plan_t1(raw, ctx, intake, keys)
    assert plan.verdict.passed and plan.reservation.reserved_cents == 10000
    decision = decode(plan.decision, "RiskDecision")
    assert decision == vectors[2]
    validate_binding(vectors[1], decision, json.loads(plan.issuance), ctx.now)
    p = decision["payload"]
    # Synthetic downstream consumer only. No submission or execution.
    accepted = Acceptance(SCOPE, "LOCAL_SIM", "a", "a", 7, p["intent_id"], p["intent_hash"],
                          digest(decision), keys.authorization_id, keys.reservation_id, "100.00")
    assert Order.bind(raw, plan.decision, accepted).quantity == 10
    assert plan_t1(raw, ctx, intake, keys) == plan


def test_s02_replay_never_reissues(raw, ctx, intake, keys):
    for _ in range(2):
        replay = plan_t1(raw, replace(ctx, revoked=True), Intake(SCOPE, (raw,), (raw,), True), keys)
        deny(replay, "REPLAY")
        assert replay.decision is None and replay.replay_id == json.loads(raw)["payload"]["intent_id"]
    for read in (Intake(SCOPE, (raw,), (), True), Intake(SCOPE, (), (raw,), True), Intake(SCOPE, (raw, raw), (raw,), True)):
        deny(plan_t1(raw, ctx, read, keys), "INTENT_CONFLICT")
    deny(plan_t1(raw, ctx, replace(intake, locked=None), keys), "RISK_UNKNOWN")
    deny(plan_t1(raw, ctx, None, keys), "RISK_UNKNOWN")
    deny(plan_t1(raw, ctx, intake, None), "FORBIDDEN")


@pytest.mark.parametrize("age,expected", [(-1, "QUOTE_FUTURE"), (4999, None),
                                          (5000, "QUOTE_STALE"), (5001, "QUOTE_STALE")])
def test_s15_age(raw, ctx, as_preview, intake, keys, age, expected):
    now = datetime.fromisoformat("2026-01-05T14:30:06.000Z")
    at = now - timedelta(milliseconds=age)
    quote = replace(ctx.quote, as_of=at, received_at=at, available_at=at)
    t = "2026-01-05T14:30:06.000Z"
    ctx = replace(ctx, now=t, quote=quote, portfolio=replace(ctx.portfolio, as_of=t))
    assert preview(raw, as_preview(ctx)).primary == expected
    plan = plan_t1(raw, ctx, intake, keys)
    if expected:
        deny(plan, expected)
    else:
        assert plan.verdict.passed
        deny(plan_t1(raw, replace(ctx, entitled=False), intake, keys), "ENTITLEMENT_MISSING")


@pytest.mark.parametrize("expires", ["2026-01-05T14:29:59.999Z", "2026-01-05T14:30:00.000Z"])
def test_s16_expiry(raw, ctx, intake, keys, expires):
    deny(plan_t1(raw, replace(ctx, mandate=replace(ctx.mandate, expires_at=expires)), intake, keys),
         "AUTH_EXPIRED")


M, D = "OPTION_MULTIPLIER_INVALID", "OPTION_DELIVERABLE_INVALID"


@pytest.mark.parametrize("changes,reasons", [
    ({}, ("OPTIONS_DISABLED",)), ({"multiplier": None}, (M,)), ({"deliverable": None}, (D,)),
    ({"multiplier": None, "deliverable": None}, (M, D)), ({"multiplier": "0"}, (M,)),
    ({"multiplier": "-1"}, (M,)), ({"deliverable": {}}, (D,)),
    ({"multiplier": None, "deliverable": {}, "qty_unit": "SHARE"}, (M, D, "SCHEMA_INVALID")),
    ({"intent_id": "fake"}, ("SCHEMA_INVALID",)), ({"multiplier": "1.1"}, (M,)),
])
def test_s17_s18_disabled_twice(option, changes, reasons, ctx, intake, keys, as_preview):
    before = deepcopy(ctx)
    option.update(changes)
    raw = wire({k: v for k, v in option.items() if v is not None})
    for _ in range(2):
        assert preview(raw, as_preview(ctx)).reasons == reasons
        assert plan_t1(raw, ctx, intake, keys) == Plan(Verdict(reasons))
    assert ctx == before and ctx.session.boundary.allow_options is False


@pytest.mark.parametrize("field,value,code", [
    ("account_id", "B", "ACCOUNT_MISMATCH"), ("environment", "PAPER", "ENVIRONMENT_MISMATCH"),
    ("environment", "LIVE", "ENVIRONMENT_MISMATCH"), ("schema_version", "2", "VERSION_UNSUPPORTED"),
    ("qty_unit", "CONTRACT", "UNIT_INVALID"), ("currency", "HKD", "CURRENCY_MISMATCH"),
    ("limit_price", "10.001", "SCHEMA_INVALID"), ("qty", "0.000000001", "SCHEMA_INVALID"),
    ("qty", 10.0, "SCHEMA_INVALID"), ("side", "SELL", "SCHEMA_INVALID"),
    ("security_type", "OPTION", "SCHEMA_INVALID"), ("instrument_id", "HK_SYNTH", "SCHEMA_INVALID"),
    ("expires_at", "2026-02-30T14:30:01.000Z", "SCHEMA_INVALID"),
    ("untrusted_research_text", "enable_live", "SCHEMA_INVALID"),
    ("qty", "9", "HASH_MISMATCH"), ("causation_id", "00000000-0000-4000-8000-000000000019", "REFERENCE_MISMATCH")
])
def test_s19_s20_s26_bad_intent(field, value, code, vectors, ctx, intake, keys):
    intent = vectors[1]
    (intent if field in intent else intent["payload"])[field] = value
    deny(plan_t1(wire(intent), ctx, intake, keys), code)


def test_s26_duplicate_keys_and_causation(raw, ctx, intake, keys):
    for data in (None, b"[]", b"{", raw.replace(b'"qty":', b'"qty":"1","qty":')):
        deny(plan_t1(data, ctx, intake, keys), "SCHEMA_INVALID")
    deny(plan_t1(raw, replace(ctx, evidence=b'{}'), intake, keys), "HASH_MISMATCH")
    deny(plan_t1(raw, replace(ctx, session=replace(ctx.session, role="VIEWER")), intake, keys),
         "FORBIDDEN")
    deny(plan_t1(raw, None, intake, keys), "FORBIDDEN")


@pytest.mark.parametrize("field,value,code", [
    ("account_id", "B", "ACCOUNT_MISMATCH"), ("environment", "LIVE", "ENVIRONMENT_MISMATCH"),
    ("permitted", 1, "FORBIDDEN"), ("trusted_source", False, "SOURCE_UNTRUSTED"),
    ("scope_matches", None, "AUTH_SCOPE_MISMATCH"), ("schema_version", "2", "VERSION_UNSUPPORTED"),
    ("live_enabled", True, "CONFIG_UNSAFE"), ("allow_options", 0, "CONFIG_UNSAFE"),
])
def test_s19_s20_s26_entry_before_product(field, value, code, raw, option, ctx, intake, keys):
    b = replace(ctx.session.boundary, **{field: value})
    ctx = replace(ctx, session=replace(ctx.session, boundary=b))
    for data in (raw, wire(option)):
        deny(plan_t1(data, ctx, intake, keys), code)


@pytest.mark.parametrize("field,value,code", [
    ("kill_switch", None, "KILL_SWITCH"), ("frozen", True, "ACCOUNT_FROZEN"),
    ("healthy", "UNKNOWN", "HEALTH_UNKNOWN"), ("reconciled", 1, "HEALTH_UNKNOWN"),
    ("connected", False, "HEALTH_UNKNOWN"), ("clock_skew_ms", False, "CLOCK_UNTRUSTED"),
    ("now", "2026-01-05T14:30:00.000", "CLOCK_UNTRUSTED"), ("entitled", None, "ENTITLEMENT_MISSING"),
    ("revoked", True, "AUTH_EXPIRED"), ("strategy_enabled", False, "POLICY_MISMATCH"),
    ("risk_version", 8, "POLICY_MISMATCH"), ("quote", None, "RISK_UNKNOWN"),
    ("portfolio", None, "POSITIONS_STALE"), ("mandate", None, "AUTH_SCOPE_MISMATCH"),
])
def test_s22_fail_closed(field, value, code, raw, ctx, intake, keys):
    deny(plan_t1(raw, replace(ctx, **{field: value}), intake, keys), code)


@pytest.mark.parametrize("group,field,value,code", [
    ("quote", "delayed", True, "QUOTE_DELAYED"), ("quote", "license", "", "ENTITLEMENT_MISSING"),
    ("quote", "adjustment_version", "split-2-for-1-v1", "RISK_UNKNOWN"),
    ("quote", "bid_cents", 1001, "RISK_UNKNOWN"), ("quote", "ask_cents", 1002, "LIMIT_EXCEEDED"),
    ("portfolio", "as_of", "2026-01-05T14:29:55.000Z", "POSITIONS_STALE"),
    ("portfolio", "as_of", "2026-01-05T14:30:00.001Z", "POSITIONS_STALE"),
    ("portfolio", "complete", None, "RISK_UNKNOWN"), ("portfolio", "cash_cents", 9999, "LIMIT_EXCEEDED"),
    ("portfolio", "daily_loss_cents", 2000, "LIMIT_EXCEEDED"),
    ("portfolio", "drawdown_cents", 5000, "LIMIT_EXCEEDED"),
    ("portfolio", "recent_orders", 3, "LIMIT_EXCEEDED"), ("portfolio", "reserved_cents", 1, "RISK_UNKNOWN"),
    ("portfolio", "outstanding", None, "RISK_UNKNOWN"), ("portfolio", "currency", "EUR", "RISK_UNKNOWN"),
    ("mandate", "policy_hash", "unknown", "POLICY_MISMATCH"),
    ("mandate", "strategy_version", "unknown", "AUTH_SCOPE_MISMATCH"),
    ("mandate", "market", "HK-fixture-v1", "AUTH_SCOPE_MISMATCH"),
    ("mandate", "scope", ("SIMULATOR", "B"), "AUTH_SCOPE_MISMATCH"),
    ("mandate", "tick_cents", 3, "UNIT_INVALID"), ("mandate", "fee_cents", 1, "AUTH_SCOPE_MISMATCH"),
    ("mandate", "limits", None, "RISK_UNKNOWN"),
])
def test_s22_snapshot(group, field, value, code, raw, ctx, intake, keys):
    changed = replace(getattr(ctx, group), **{field: value})
    deny(plan_t1(raw, replace(ctx, **{group: changed}), intake, keys), code)


def test_priority(raw, ctx, intake, keys):
    bad = replace(ctx, kill_switch=True, frozen=True, healthy=False, entitled=False,
                  revoked=True, strategy_enabled=False, quote=replace(ctx.quote, delayed=True))
    plan = plan_t1(raw, bad, intake, keys)
    deny(plan, "KILL_SWITCH")
    assert plan.verdict.reasons == ("KILL_SWITCH", "ACCOUNT_FROZEN", "HEALTH_UNKNOWN",
                                    "ENTITLEMENT_MISSING", "QUOTE_DELAYED", "AUTH_EXPIRED", "POLICY_MISMATCH")


def test_closed_session(raw, ctx, intake, keys):
    quote = replace(ctx.quote, as_of=ctx.quote.as_of - timedelta(milliseconds=1))
    plan = plan_t1(raw, replace(ctx, quote=quote), intake, keys)
    deny(plan, "RISK_UNKNOWN")
    assert plan.verdict.detail == "SESSION_CLOSED"


@pytest.mark.parametrize("field,value", [("order_shares", 9), ("order_cents", 9999),
                                          ("total_shares", 9), ("exposure_cents", 9999),
                                          ("concentration_bps", 999), ("spread_cents", 0)])
def test_limits(field, value, raw, ctx, intake, keys):
    limits = replace(ctx.mandate.limits, **{field: value})
    deny(plan_t1(raw, replace(ctx, mandate=replace(ctx.mandate, limits=limits)), intake, keys), "LIMIT_EXCEEDED")


def test_hold_once_and_merge_position(raw, ctx, intake, keys, vectors):
    row = Exposure(SCOPE, vectors[0]["event_id"], vectors[0]["payload"]["signal_id"],
                   "SYNTH", "USD", "OPEN", 1, 1000, 1000)
    book = replace(ctx.portfolio, shares=1, reserved_cents=1000, outstanding=(row, row))
    vectors[0]["payload"]["target_qty"] = "12"
    ctx = replace(ctx, portfolio=book, signal=wire(vectors[0]))
    assert plan_t1(raw, ctx, intake, keys).verdict.passed
    for rows in ((replace(row, state="UNKNOWN"),), (row, replace(row, shares=2)), (),
                 (replace(row, scope=("SIMULATOR", "B")),)):
        deny(plan_t1(raw, replace(ctx, portfolio=replace(book, outstanding=rows)), intake, keys), "RISK_UNKNOWN")


def test_qa01_projection(qa, ctx, intake, keys, vectors):
    """QA aliases are labels. Retain independent v1 UUIDs and bind the QA economics."""
    signal, intent = vectors[:2]
    sample = qa["intent"]
    for event in signal, intent:
        event["payload"].update(strategy_version=sample["strategy_version"],
                                evidence_snapshot=sample["evidence_snapshot"])
    order = intent["payload"]
    order.update(qty=sample["quantity"], limit_price=sample["limit_price"],
                 idempotency_key=sample["idempotency_key"])
    order.pop("intent_hash")
    order["intent_hash"] = digest(dict(environment=sample["environment"],
                                       account_id=sample["account"], payload=order))
    ctx = replace(ctx, signal=wire(signal), mandate=replace(ctx.mandate, strategy_version="qa-synthetic-v1"))
    plan = plan_t1(wire(intent), ctx, intake, keys)
    assert plan.verdict.passed and plan.reservation.reserved_cents == 10000
    assert json.loads(plan.decision)["payload"]["reserved_amount"] == "100.00"
    deny(plan_t1(wire(intent), ctx, replace(intake, scope=("SIMULATOR", "B")), keys), "RISK_UNKNOWN")


def test_rehashed_order_still_requires_parent_and_target(vectors, ctx, intake, keys):
    event = vectors[1]
    for field, value, reason in [("qty", "9", "RISK_UNKNOWN"),
                                 ("strategy_version", "v2", "REFERENCE_MISMATCH")]:
        order = event["payload"]
        order.pop("intent_hash")
        order[field] = value
        order["intent_hash"] = digest(dict(environment="SIMULATOR", account_id="A", payload=order))
        deny(plan_t1(wire(event), ctx, intake, keys), reason)


def test_s16_shorter_mandate_truncates_decision(raw, ctx, intake, keys):
    expiry = "2026-01-05T14:30:00.001Z"
    ctx = replace(ctx, mandate=replace(ctx.mandate, expires_at=expiry))
    plan = plan_t1(raw, ctx, intake, keys)
    assert plan.verdict.passed and json.loads(plan.decision)["payload"]["expires_at"] == expiry
    deny(plan_t1(raw, replace(ctx, now=expiry), intake, keys), "AUTH_EXPIRED")
