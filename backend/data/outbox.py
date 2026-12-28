"""Internal SIMULATOR/A persistence. Call inside the caller's account transaction."""

import hashlib
import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from jsonschema import Draft202012Validator
from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb

_ROOT = Path(__file__).resolve().parents[2] / "contracts/v1"
_SCHEMA = Draft202012Validator(json.loads((_ROOT / "events.schema.json").read_text()))
_POLICY = json.loads((_ROOT / "examples/policy.json").read_text())
SCOPE = ("SIMULATOR", "A")


def digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def require_scope(scope):
    if scope != SCOPE:
        raise ValueError("FORBIDDEN")


def require_transaction(conn):
    if conn.info.transaction_status != TransactionStatus.INTRANS:
        raise RuntimeError("explicit account transaction required")


def _utc(value):
    try:
        instant = datetime.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("SCHEMA_INVALID") from exc
    if instant.isoformat(timespec="milliseconds").replace("+00:00", "Z") != value:
        raise ValueError("SCHEMA_INVALID")
    return instant


def _event(event, kind):
    if event.get("event_type") != kind or not _SCHEMA.is_valid(event):
        raise ValueError("SCHEMA_INVALID")
    if _utc(event["occurred_at"]) > _utc(event["recorded_at"]):
        raise ValueError("SCHEMA_INVALID")
    return event["payload"]


def canonical_intent(intent):
    payload = _event(intent, "OrderIntent").copy()
    expected = payload.pop("intent_hash")
    actual = digest(dict(environment=intent["environment"], account_id=intent["account_id"],
                         payload=payload))
    if actual != expected:
        raise ValueError("HASH_MISMATCH")
    _utc(payload["expires_at"])
    return intent["payload"]


def validate_binding(intent, decision, issuance, now):
    """Check an already authenticated issuer's separate record. Never issue a grant."""
    order = canonical_intent(intent)
    risk = _event(decision, "RiskDecision")
    if (decision["causation_id"] != intent["event_id"]
            or decision["event_id"] == intent["event_id"]
            or decision["correlation_id"] != intent["correlation_id"]
            or risk["intent_id"] != order["intent_id"]
            or risk["intent_hash"] != order["intent_hash"]):
        raise ValueError("REFERENCE_MISMATCH")
    evaluated = _utc(risk["evaluated_at"])
    expiry = _utc(risk["expires_at"])
    current = _utc(now)
    if not risk["allowed"]:
        if issuance is not None:
            raise ValueError("AUTH_SCOPE_MISMATCH")
        return
    expected = dict(environment=intent["environment"], account_id=intent["account_id"],
                    decision_event_id=decision["event_id"], decision_hash=digest(decision),
                    authorization_id=risk["authorization_id"], reservation_id=risk["reservation_id"])
    if (not isinstance(issuance, dict)
            or issuance.keys() != expected.keys() | {"valid_from", "expires_at", "risk_version"}
            or any(issuance[k] != v for k, v in expected.items())
            or type(issuance["risk_version"]) is not int or issuance["risk_version"] < 1):
        raise ValueError("AUTH_SCOPE_MISMATCH")
    if not (_utc(intent["recorded_at"]) <= evaluated <= _utc(decision["occurred_at"])
            and _utc(decision["recorded_at"]) <= current
            and _utc(issuance["valid_from"]) <= current < expiry
            <= min(_utc(order["expires_at"]), _utc(issuance["expires_at"]))):
        raise ValueError("AUTH_EXPIRED")
    if (_POLICY.get("live_enabled") is not False or _POLICY.get("allow_options") is not False
            or risk["policy_hash"] != digest(_POLICY)
            or risk["policy_version"] != _POLICY["policy_version"]):
        raise ValueError("POLICY_MISMATCH")
    amount = Decimal(order["limit_price"]) * int(order["qty"])
    if not (risk["max_qty"] == order["qty"]
            and Decimal(risk["reserved_amount"]) == amount == Decimal(risk["max_notional"])):
        raise ValueError("LIMIT_EXCEEDED")


def _existing(conn, scope, order):
    rows = conn.execute("""
        SELECT intent, decision FROM data01.intake
        WHERE environment = %s AND account_id = %s
          AND (intent_id = %s OR idempotency_key = %s)
    """, (*scope, order["intent_id"], order["idempotency_key"])).fetchall()
    if not rows:
        return None
    if len(rows) != 1 or rows[0][0]["payload"] != order:
        raise ValueError("INTENT_CONFLICT")
    return rows[0][1]


_INTERNAL = object()


def _read_scope(conn, scope, action, viewer, audit, intent=None):
    if viewer is _INTERNAL and audit is _INTERNAL:
        return require_scope(scope)
    # The optional paired observer can only record a real scope denial. Never
    # turn it into an alternate path to the internal account queries.
    from .order_reads import Denials
    if type(audit) is not Denials or viewer is None:
        raise RuntimeError("ORDER_READ_BINDING")
    audit._check(conn, viewer, scope, action, intent)
    raise RuntimeError("ORDER_READ_TARGET")


def replay(conn, scope, intent, *, viewer=_INTERNAL, audit=_INTERNAL):
    """Read the winner under a reacquired account lock after rolling back all of T1."""
    _read_scope(conn, scope, "replay", viewer, audit, intent)
    require_transaction(conn)
    original = _existing(conn, scope, canonical_intent(intent))
    if original is None:
        # A collision on an event, grant or reservation alone is not a replay.
        raise ValueError("REFERENCE_MISMATCH")
    return original


def record(conn, scope, intent, decision, issuance, now):
    """Return (created, original decision). Let UniqueViolation abort the outer T1."""
    require_scope(scope)
    require_transaction(conn)
    order = canonical_intent(intent)
    original = _existing(conn, scope, order)
    if original is not None:
        return False, original
    validate_binding(intent, decision, issuance, now)
    grant = (Jsonb(issuance), digest(issuance)) if issuance is not None else (None, None)
    # A racing loser must also roll back any earlier writes in the account transaction.
    inserted = conn.execute("""
        INSERT INTO data01.intake
            (environment, account_id, intent, decision, issuance, issuance_hash)
        VALUES (%s, %s, %s, %s, %s, %s)
        RETURNING decision
    """, (*scope, Jsonb(intent), Jsonb(decision), *grant)).fetchone()
    return True, inserted[0]


def pending(conn, scope, *, viewer=_INTERNAL, audit=_INTERNAL):
    """Scan on a fresh snapshot after H2, never on the submitting transaction."""
    _read_scope(conn, scope, "pending", viewer, audit)
    return [row[0] for row in conn.execute("""
        SELECT o.intent_id FROM data01.outbox o
        LEFT JOIN data01.delivery d USING (environment, account_id, intent_id)
        WHERE o.environment = %s AND o.account_id = %s AND d.intent_id IS NULL
        ORDER BY o.intent_id
    """, scope)]


def receive(conn, scope, intent_id):
    """Dedupe a local notification, atomically with durable downstream work."""
    require_scope(scope)
    require_transaction(conn)
    row = conn.execute("""
        SELECT i.intent, i.decision, i.issuance, i.issuance_hash
        FROM data01.intake i JOIN data01.outbox o USING (environment, account_id, intent_id)
        WHERE i.environment = %s AND i.account_id = %s AND i.intent_id = %s
    """, (*scope, intent_id)).fetchone()
    if (row is None or digest(row[2]) != row[3]
            or digest(row[1]) != row[2].get("decision_hash")
            or canonical_intent(row[0])["intent_hash"] != row[1]["payload"]["intent_hash"]):
        raise ValueError("REFERENCE_MISMATCH")
    inserted = conn.execute("""
        INSERT INTO data01.delivery (environment, account_id, intent_id, authorization_id)
        VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING intent_id
    """, (*scope, intent_id, row[2]["authorization_id"])).fetchone()
    return row[:3] if inserted else None
