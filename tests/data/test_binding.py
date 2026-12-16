from pathlib import Path

import pytest
from pglast import parse_sql

from backend.data.outbox import canonical_intent, digest, pending, validate_binding


def test_parse_both_directions():
    for direction in ("up", "down"):
        sql = Path(f"db/migrations/001_simulator.{direction}.sql").read_text()
        assert len(parse_sql(sql)) > 2


def test_allowed_and_denied(binding, denial):
    validate_binding(*binding)
    intent, _, issuance, now = binding
    validate_binding(intent, denial, None, now)
    with pytest.raises(ValueError, match="AUTH_SCOPE_MISMATCH"):
        validate_binding(intent, denial, issuance, now)


@pytest.mark.parametrize("scope", [("SIMULATOR", "B"), ("LIVE", "A"), ("PAPER", "A"), None])
def test_no_cross_scope_lookup(scope):
    with pytest.raises(ValueError, match="FORBIDDEN"):
        pending(None, scope)


@pytest.mark.parametrize("field,value", [
    ("environment", "LIVE"), ("account_id", "B"), ("schema_version", "2.0.0"),
    ("recorded_at", "2026-01-05T14:29:59.999Z"),
])
def test_invalid_intent(binding, field, value):
    with pytest.raises(ValueError, match="SCHEMA_INVALID"):
        canonical_intent(dict(binding[0], **{field: value}))


def test_hash_recomputed(binding):
    binding[0]["payload"]["qty"] = "11"
    with pytest.raises(ValueError, match="HASH_MISMATCH"):
        validate_binding(*binding)


@pytest.mark.parametrize("field,value", [
    ("decision_event_id", "wrong"), ("reservation_id", "wrong"), ("account_id", "B"),
    ("authorization_id", None), ("risk_version", True), ("decision_hash", "wrong"),
])
def test_wrong_grant(binding, field, value):
    binding[2][field] = value
    with pytest.raises(ValueError, match="AUTH_SCOPE_MISMATCH"):
        validate_binding(*binding)


def test_missing_grant_and_expiry(binding):
    intent, decision, issuance, now = binding
    with pytest.raises(ValueError, match="AUTH_SCOPE_MISMATCH"):
        validate_binding(intent, decision, None, now)
    with pytest.raises(ValueError, match="AUTH_EXPIRED"):
        validate_binding(intent, decision, issuance, issuance["expires_at"])


@pytest.mark.parametrize("key,value,code", [
    ("intent_hash", "0" * 64, "REFERENCE_MISMATCH"), ("reserved_amount", "99.99", "LIMIT_EXCEEDED"),
    ("max_qty", "11", "LIMIT_EXCEEDED"), ("policy_hash", "0" * 64, "POLICY_MISMATCH"),
])
def test_bad_decision(binding, key, value, code):
    binding[1]["payload"][key] = value
    binding[2]["decision_hash"] = digest(binding[1])
    with pytest.raises(ValueError, match=code):
        validate_binding(*binding)
