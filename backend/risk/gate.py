"""Pure v1 checks and T1 proposals. No persistence, grant consumption or dispatch."""

import json
import re
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path

from backend.core.contracts import SCOPE, amount, cents, decode, digest
from backend.data.outbox import canonical_intent
from backend.data.quotes import Quote, screen
from backend.options.chain import Context, Rejected, preview_option

from .model import Exposure, Inputs, Intake, Keys, Limits, Mandate, Plan, Portfolio, Session, Verdict

_POLICY = json.loads((Path(__file__).resolve().parents[2] /
                      "contracts/v1/examples/policy.json").read_bytes())
_POLICY_HASH = digest(_POLICY)
_WINDOW = timedelta(milliseconds=_POLICY["position_max_age_ms_exclusive"])
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}")
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
_ROLES = {"PREVIEW": "RISK", "T1": "RISK", "T2": "EXECUTOR",
          "CALL": "EXECUTOR", "H3": "LOCAL_SIM", "CANCEL": "RECOVERY",
          "RECONCILE": "RECOVERY", "REPORT": "LOCAL_SIM"}
_INVALID = (ValueError, TypeError, AttributeError, KeyError, OverflowError, RecursionError)


def _instant(value):
    dt = datetime.fromisoformat(value)
    if not value.endswith("Z") or dt.isoformat(timespec="milliseconds").replace("+00:00", "Z") != value:
        raise ValueError("CLOCK_UNTRUSTED")
    return dt


def _wire(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("SCHEMA_INVALID")
    return obj


def _object(raw):
    if type(raw) is not bytes:
        raise ValueError("SCHEMA_INVALID")
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    if type(value) is not dict:
        raise ValueError("SCHEMA_INVALID")
    return value


def _natural(value, minimum=0):
    return type(value) is int and minimum <= value < 10**20


def _access(session, operation, event):
    if type(session) is not Session or type(session.boundary) is not Context:
        return "FORBIDDEN"
    b = session.boundary
    if b.environment != SCOPE[0] or event.get("environment", b.environment) != SCOPE[0]:
        return "ENVIRONMENT_MISMATCH"
    if b.account_id != SCOPE[1] or event.get("account_id", b.account_id) != SCOPE[1]:
        return "ACCOUNT_MISMATCH"
    if (b.permitted is not True or operation not in _ROLES or session.role != _ROLES[operation]
            or session.operation != operation or not isinstance(session.principal, str)
            or not _ID.fullmatch(session.principal)):
        return "FORBIDDEN"
    if b.trusted_source is not True:
        return "SOURCE_UNTRUSTED"
    if b.scope_matches is not True:
        return "AUTH_SCOPE_MISMATCH"
    if b.live_enabled is not False or b.allow_options is not False:
        return "CONFIG_UNSAFE"
    if b.schema_version != "1.0.0" or event.get("schema_version", "1.0.0") != "1.0.0":
        return "VERSION_UNSUPPORTED"
    return None


def _validate(raw, ctx, operation):
    """Return authenticated event and target, or an audit-only rejection."""
    if type(ctx) is not Inputs:
        return Verdict(("FORBIDDEN",))
    try:
        event = _object(raw)
    except _INVALID:
        return Verdict((_access(ctx.session, operation, {}) or "SCHEMA_INVALID",))
    denied = _access(ctx.session, operation, event)
    if denied:
        return Verdict((denied,))
    if event.get("security_type") == "OPTION":
        try:
            result = preview_option(event, context=ctx.session.boundary, as_of=ctx.now)
            return Verdict((result.status,))
        except Rejected as exc:
            return Verdict(exc.reasons)
    m = ctx.mandate
    if type(m) is not Mandate or m.scope != SCOPE:
        return Verdict(("AUTH_SCOPE_MISMATCH",))
    if type(ctx.portfolio) is Portfolio and ctx.portfolio.scope != SCOPE:
        return Verdict(("AUTH_SCOPE_MISMATCH",))
    try:
        intent = decode(raw, "OrderIntent")
        signal = decode(ctx.signal, "Signal")
        evidence = _object(ctx.evidence)
        order = canonical_intent(intent)
    except ValueError as exc:
        code = str(exc)
        return Verdict((code if code in {
            "ENVIRONMENT_MISMATCH", "ACCOUNT_MISMATCH", "VERSION_UNSUPPORTED", "UNIT_INVALID",
            "CURRENCY_MISMATCH", "HASH_MISMATCH"
        } else "SCHEMA_INVALID",))
    parent = signal["payload"]
    if digest(evidence) != parent["source_data_hash"] or order["source_data_hash"] != digest(evidence):
        return Verdict(("HASH_MISMATCH",))
    if (set(evidence) != {"instrument_id", "currency", "source", "price", "source_time", "delayed"}
            or evidence["source"] != "synthetic" or evidence["delayed"] is not False
            or evidence["instrument_id"] != "SYNTH" or evidence["currency"] != "USD"
            or not 0 < cents(evidence["price"]) < 10**11
            or evidence["source_time"] != parent["as_of"]
            or not parent["as_of"] <= signal["occurred_at"] <= signal["recorded_at"] <= intent["occurred_at"]
            or signal["event_id"] != intent["causation_id"] or signal["event_id"] == intent["event_id"]
            or signal["correlation_id"] != intent["correlation_id"]
            or any(order[k] != v for k, v in parent.items() if k not in ("target_qty", "as_of"))):
        return Verdict(("REFERENCE_MISMATCH",))
    if (m.strategy_run_id != order["strategy_run_id"] or m.strategy_version != order["strategy_version"]
            or (m.market, m.instrument, m.security_type, m.side, m.order_type, m.tif, m.currency)
            != ("US-fixture-v1", "SYNTH", "STOCK", "BUY", "LIMIT", "DAY", "USD")
            or not _natural(m.tick_cents, 1) or not _natural(m.fee_cents) or m.fee_cents != 0):
        return Verdict(("AUTH_SCOPE_MISMATCH",))
    if cents(order["limit_price"]) % m.tick_cents:
        return Verdict(("UNIT_INVALID",))
    return intent, int(parent["target_qty"])


def _book(p, own):
    if (type(p) is not Portfolio or p.complete is not True or p.scope != SCOPE
            or p.currency != "USD" or not _ID.fullmatch(p.snapshot_id)
            or type(p.outstanding) is not tuple
            or not all(_natural(n) for n in (p.cash_cents, p.shares, p.reserved_cents,
                                             p.daily_loss_cents, p.drawdown_cents, p.recent_orders))):
        raise ValueError("PORTFOLIO_UNKNOWN")
    orders, holds = {}, {}
    for row in p.outstanding:
        if (type(row) is not Exposure or row.scope != SCOPE or row.currency != "USD"
                or row.instrument != "SYNTH" or row.state not in ("READY", "ATTEMPTED", "OPEN", "UNKNOWN")
                or not _UUID.fullmatch(row.intent_id) or not _UUID.fullmatch(row.reservation_id)
                or not _natural(row.shares, 1) or not _natural(row.limit_cents, 1)
                or not _natural(row.reserved_cents, 1)
                or row.shares * row.limit_cents != row.reserved_cents
                or orders.setdefault(row.intent_id, row) != row
                or holds.setdefault(row.reservation_id, row) != row):
            raise ValueError("EXPOSURE_UNKNOWN")
    if sum(r.reserved_cents for r in orders.values()) != p.reserved_cents:
        raise ValueError("RESERVATION_MISMATCH")
    if own is not None and orders.pop(own.intent_id, None) != own:
        raise ValueError("RESERVATION_MISMATCH")
    return tuple(orders.values())


def _limits(ctx, order, target, own):
    p, q, limits = ctx.portfolio, ctx.quote, ctx.mandate.limits
    others = _book(p, own)
    if (type(limits) is not Limits or not all(_natural(v) for v in asdict(limits).values())
            or limits.concentration_bps > 10000 or any(r.state == "UNKNOWN" for r in others)
            or any(r.intent_id == order["intent_id"] for r in others)):
        raise ValueError("RISK_UNKNOWN")
    qty, price = int(order["qty"]), cents(order["limit_price"])
    cost = qty * price
    total = p.shares + sum(r.shares for r in others) + qty
    held = sum(r.reserved_cents for r in others)
    # Long only, cash funded. Stress each open buy at the greater of ask and limit.
    value = p.shares * q.ask_cents + qty * max(price, q.ask_cents)
    value += sum(r.shares * max(r.limit_cents, q.ask_cents) for r in others)
    equity = p.cash_cents + p.shares * q.bid_cents
    fits = (held + cost <= p.cash_cents and qty <= limits.order_shares
            and cost <= limits.order_cents and total <= limits.total_shares
            and value <= limits.exposure_cents and value * 10000 <= equity * limits.concentration_bps
            and q.ask_cents - q.bid_cents <= limits.spread_cents
            and p.daily_loss_cents < limits.daily_loss_cents and p.drawdown_cents < limits.drawdown_cents
            and p.recent_orders < limits.orders_per_minute)
    if fits and total != target:
        raise ValueError("TARGET_MISMATCH")
    return fits


def _risk(ctx, intent, target, own=None):
    m, p, q = ctx.mandate, ctx.portfolio, ctx.quote
    reasons = []
    if ctx.kill_switch is not False:
        reasons.append("KILL_SWITCH")
    if ctx.frozen is not False:
        reasons.append("ACCOUNT_FROZEN")
    try:
        now = _instant(ctx.now)
        if not _natural(ctx.clock_skew_ms) or ctx.clock_skew_ms or intent["recorded_at"] > ctx.now:
            reasons.append("CLOCK_UNTRUSTED")
    except _INVALID:
        return Verdict(tuple(reasons + ["CLOCK_UNTRUSTED"]))
    if ctx.connected is not True or ctx.healthy is not True or ctx.reconciled is not True:
        reasons.append("HEALTH_UNKNOWN")
    try:
        fresh = timedelta(0) <= now - _instant(p.as_of) < _WINDOW
    except _INVALID:
        fresh = False
    if not fresh:
        reasons.append("POSITIONS_STALE")
    if ctx.entitled is not True or (type(q) is Quote and q.license != "SYNTHETIC_ONLY"):
        reasons.append("ENTITLEMENT_MISSING")
    unknown = ""
    try:
        if (type(q) is not Quote or q.instrument_id != m.instrument or q.calendar_version != m.market
                or q.adjustment_version != "raw-v1" or not _ID.fullmatch(q.snapshot_id)):
            raise ValueError("QUOTE_UNKNOWN")
        screen(q, now)
        if q.ask_cents >= 10**11 or q.bid_cents % m.tick_cents or q.ask_cents % m.tick_cents:
            raise ValueError("QUOTE_UNKNOWN")
    except _INVALID as exc:
        if str(exc) in ("QUOTE_DELAYED", "QUOTE_FUTURE", "QUOTE_STALE"):
            reasons.append(str(exc))
        else:
            unknown = str(exc) if str(exc) in ("SESSION_CLOSED", "QUOTE_CROSSED") else "QUOTE_UNKNOWN"
    order = intent["payload"]
    try:
        valid = _instant(m.valid_from) <= now < min(_instant(m.expires_at), _instant(order["expires_at"]))
    except _INVALID:
        valid = False
    if not valid or ctx.revoked is not False or intent["occurred_at"][:10] != ctx.now[:10]:
        reasons.append("AUTH_EXPIRED")
    if (m.policy_hash != _POLICY_HASH or ctx.strategy_enabled is not True
            or not _natural(ctx.risk_version, 1) or not _natural(m.risk_version, 1)
            or m.risk_version != ctx.risk_version):
        reasons.append("POLICY_MISMATCH")
    if not unknown and fresh and not any(code.startswith("QUOTE_") for code in reasons):
        try:
            if not _limits(ctx, order, target, own):
                reasons.append("LIMIT_EXCEEDED")
        except _INVALID:
            unknown = "EXPOSURE_UNKNOWN"
    if unknown:
        reasons.append("RISK_UNKNOWN")
    return Verdict(tuple(reasons), unknown)


def preview(raw: bytes, ctx: Inputs) -> Verdict:
    try:
        checked = _validate(raw, ctx, "PREVIEW")
        if isinstance(checked, Verdict):
            return checked
        return _risk(ctx, *checked)
    except _INVALID:
        return Verdict(("RISK_UNKNOWN",))


def _binding(intent, ctx, decision, issuance, reservation):
    # Persist this independently at T1. Do not reconstruct a missing anchor at T2.
    return digest(dict(issuer="RISK", intent=intent, signal=_object(ctx.signal),
                       evidence=_object(ctx.evidence), mandate=asdict(ctx.mandate),
                       decision=decision, issuance=issuance, reservation=asdict(reservation)))


def _plan(intent, target, ctx, keys):
    order, m = intent["payload"], ctx.mandate
    verdict = _risk(ctx, intent, target)
    if ("CLOCK_UNTRUSTED" in verdict.reasons or type(ctx.portfolio) is not Portfolio
            or ctx.portfolio.scope != SCOPE or not isinstance(ctx.portfolio.snapshot_id, str)
            or not _ID.fullmatch(ctx.portfolio.snapshot_id)):
        return Plan(verdict)
    if type(keys) is not Keys:
        return Plan(Verdict(("FORBIDDEN",)))
    ids = (keys.event_id, keys.decision_id, keys.authorization_id, keys.reservation_id)
    if (not all(_UUID.fullmatch(k) for k in ids) or len(set(ids)) != 4
            or set(ids).intersection((intent["event_id"], intent["causation_id"], order["intent_id"]))):
        return Plan(Verdict(("REFERENCE_MISMATCH",)))
    try:
        _instant(m.expires_at)
    except _INVALID:
        return Plan(verdict)
    risk = dict(decision_id=keys.decision_id, intent_id=order["intent_id"],
                intent_hash=order["intent_hash"], snapshot_id=ctx.portfolio.snapshot_id,
                policy_version=_POLICY["policy_version"], policy_hash=_POLICY_HASH,
                evaluated_at=ctx.now, expires_at=min(m.expires_at, order["expires_at"]),
                allowed=verdict.passed, reason_codes=list(verdict.reasons))
    decision = dict(intent, event_type="RiskDecision", event_id=keys.event_id,
                    causation_id=intent["event_id"], occurred_at=ctx.now, recorded_at=ctx.now,
                    payload=risk)
    if not verdict.passed:
        return Plan(verdict, _wire(decision))
    if any(r.reservation_id == keys.reservation_id for r in ctx.portfolio.outstanding):
        return Plan(Verdict(("REFERENCE_MISMATCH",)))
    qty, price = int(order["qty"]), cents(order["limit_price"])
    reservation = Exposure(SCOPE, order["intent_id"], keys.reservation_id, "SYNTH", "USD",
                           "READY", qty, price, qty * price)
    cost = amount(reservation.reserved_cents)
    risk.update(authorization_id=keys.authorization_id, reservation_id=keys.reservation_id,
                max_qty=order["qty"], qty_unit="SHARE", currency="USD",
                reserved_amount=cost, max_notional=cost)
    issuance = dict(environment=SCOPE[0], account_id=SCOPE[1], decision_event_id=keys.event_id,
                    decision_hash=digest(decision), authorization_id=keys.authorization_id,
                    reservation_id=keys.reservation_id, valid_from=m.valid_from,
                    expires_at=m.expires_at, risk_version=ctx.risk_version)
    return Plan(verdict, _wire(decision), _wire(issuance), reservation,
                _binding(intent, ctx, decision, issuance, reservation))


def plan_t1(raw: bytes, ctx: Inputs, intake: Intake, keys: Keys) -> Plan:
    """Propose writes only under a caller-held lock. A replay never returns a new grant."""
    try:
        checked = _validate(raw, ctx, "T1")
        if isinstance(checked, Verdict):
            return Plan(checked)
        intent, target = checked
        if (type(intake) is not Intake or intake.scope != SCOPE or intake.locked is not True
                or type(intake.by_key) is not tuple or type(intake.by_id) is not tuple):
            return Plan(Verdict(("RISK_UNKNOWN",)))
        if intake.by_key or intake.by_id:
            if len(intake.by_id) == 1 and intake.by_key == intake.by_id:
                previous = decode(intake.by_id[0], "OrderIntent")
                if canonical_intent(previous) == intent["payload"]:
                    return Plan(Verdict(("REPLAY",)), replay_id=intent["payload"]["intent_id"])
            return Plan(Verdict(("INTENT_CONFLICT",)))
        return _plan(intent, target, ctx, keys)
    except _INVALID:
        return Plan(Verdict(("RISK_UNKNOWN",)))
