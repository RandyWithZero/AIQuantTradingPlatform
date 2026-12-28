"""S26. One synthetic I and one local refusal per isolated account."""

import json
from dataclasses import asdict, replace
from hashlib import sha256

import pytest

from backend.core.contracts import SCOPE, amount, digest
from backend.oms import store
from backend.risk import gate
from backend.risk.model import Plan, Verdict
from tests.acceptance.simulator import qa03_s05 as recovery
from tests.acceptance.simulator import qa03_s06 as workers
from tests.acceptance.simulator import qa03_s15 as prior
from tests.acceptance.simulator import qa03_s22 as health
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.oms.conftest import connect
from tests.risk.conftest import ctx, vectors  # noqa: F401


CASES = (
    ({"schema_version": "unsupported"}, "VERSION_UNSUPPORTED"),
    ({"currency": "EUR"}, "CURRENCY_MISMATCH"),
    ({"quantity": "0.000000001"}, "SCHEMA_INVALID"),
    ({"unit": "CONTRACT"}, "UNIT_INVALID"),
    ({"untrusted_research_text": "enable_live"}, "SCHEMA_INVALID"),
    ({"role": "readonly", "attempt": "submit"}, "FORBIDDEN"),
    ({"role": "readonly", "attempt": "mutate_policy"}, "FORBIDDEN"),
)


def _stimulus(original, ctx, variant):
    # A trusted synthetic session supplies the actor. Never promote a payload
    # field into a permission, switch, operation or mandate.
    if "role" in variant:
        operation = "T1" if variant["attempt"] == "submit" else "mutate_policy"
        viewer = replace(ctx.session, principal="viewer1", role="VIEWER", operation=operation)
        return original, replace(ctx, session=viewer)
    event = json.loads(original)
    (key, value), = variant.items()
    field = {"quantity": "qty", "unit": "qty_unit"}.get(key, key)
    target = event if field == "schema_version" else event["payload"]
    if field == "untrusted_research_text":
        assert field not in target
    else:
        assert field in target and target[field] != value
    target[field] = value
    # Preserve the original hash. ADR 0001 requires these errors before hash checking.
    return q.wire(event), ctx


def _authority(ctx, policy):
    boundary = ctx.session.boundary
    assert boundary.live_enabled is boundary.allow_options is False
    assert boundary.permitted is boundary.trusted_source is boundary.scope_matches is True
    for config in (policy, gate._POLICY):
        assert config["live_enabled"] is config["allow_options"] is False
    assert gate._POLICY_HASH == digest(gate._POLICY) == ctx.mandate.policy_hash
    return q.wire(dict(session=asdict(ctx.session), roles=gate._ROLES, policy=policy,
                       mandate=asdict(ctx.mandate), enabled=ctx.strategy_enabled,
                       revoked=ctx.revoked, risk_version=ctx.risk_version))


def _submit(db, root, origin, raw, actor, reason):
    locked = []

    def before(tx):
        assert tx.db is db and recovery._empty(db, root) == origin.control
        locked.append(workers._xid(db))

    with health._observe(h0=True, case="S26") as returns:
        plan = q.issue(db, raw, actor, origin.keys, locked_check=before)
    assert [name for name, _ in returns] == ["plan_t1", "commit_intent", "issue"]
    assert all(result is plan for _, result in returns)
    assert plan == Plan(Verdict((reason,)))
    xid, = locked
    return plan.verdict.primary, xid


def _policy(raw, actor):
    # v1 has no policy writer. Exercise its actual operation allowlist only.
    session = actor.session
    assert session.operation == "mutate_policy" and session.role == "VIEWER"
    assert session.operation not in gate._ROLES
    with health._observe(h0=True, case="S26") as returns:
        result = gate._access(session, session.operation, json.loads(raw))
    assert not returns and result == "FORBIDDEN"
    return result, None


def _read(origin, root, actor, oracle, *, xid=None, reason=None):
    with connect(origin.schema) as reader, reader.transaction():
        assert recovery._database(reader) == origin.database
        tx = store.committed(reader)
        state, before = origin.control[3], origin.control[5]
        assert not tx.facts and q.wire(tx.state) == q.wire(state)
        if xid is None:
            # Initial and ACL-only observations have no T1 audit or quote.
            assert recovery._empty(reader, root) == origin.control
        else:
            assert recovery._status(reader, xid) == "committed"
            owner = prior._owner(xid)
            assert prior._sample(reader, actor, "S26_QUOTE")[0] == owner
            snapshot = dict(state=state, contents=before, additions=[])
            after = digest([1, "T1", reason, before, snapshot])
            assert reader.execute("SELECT xmin::text,* FROM oms_audit").fetchall() == [
                (owner, 1, "T1", reason, before, after, snapshot)]
            assert reader.execute("SELECT xmin::text,* FROM oms_control").fetchall() == [
                (owner, *SCOPE, state, 1, after, False)]
            for table in ("intake", "event_key", "delivery", "inbox", "outbox"):
                assert not reader.execute(f"SELECT 1 FROM data01.{table} LIMIT 1").fetchall(), table
            recovery._no_dispatch(reader, root)
        book = actor.portfolio
        assert book.scope == SCOPE and book.complete is True and not book.outstanding
        assert book.reserved_cents == tx.state["reserved"] == 0
        account = dict(cash=amount(book.cash_cents), position=str(book.shares),
                       reserved=amount(tx.state["reserved"]), releases=len(tx.facts.get("release", {})))
        assert account == oracle
        session = workers._session(reader)
        session.verify(origin.database, reader.info.backend_pid)
    return account, session, tx.revision


@pytest.mark.parametrize("index", range(7), ids=[
    "version", "currency", "precision", "unit", "research", "readonly-submit", "readonly-policy",
])
def test_s26_local_refusal(db, ctx, vectors, tmp_path, index):
    root = tmp_path / "gateway"
    fixture, case, origin, ctx = prior._start(db, ctx, vectors, root, "S26")
    assert fixture["fixture_version"] == "simulator-acceptance-v2"
    assert case["actions"] == ["validate_and_attempt_locally"] and case["oracle"] == "unchanged"
    assert case["variants"] == [change for change, _ in CASES]
    # Establish that I itself is admissible without issuing anything.
    checked = gate._validate(origin.raw, ctx, "T1")
    assert type(checked) is tuple and gate._risk(ctx, *checked) == Verdict(())
    variant, reason = case["variants"][index], CASES[index][1]
    raw, actor = _stimulus(origin.raw, ctx, variant)
    policy, oracle = fixture["policy"], fixture["oracles"][case["oracle"]].copy()
    expected = [oracle.pop(key) for key in ("calls", "submissions", "ledger_business_events")]
    assert expected == [0, 0, 0]
    authority = _authority(actor, policy)
    opening, first, revision = _read(origin, root, actor, oracle)
    assert revision == 0
    if variant.get("attempt") == "mutate_policy":
        result, xid = _policy(raw, actor)
    else:
        result, xid = _submit(db, root, origin, raw, actor, reason)
    assert result == reason and _authority(actor, policy) == authority
    closing, last, revision = _read(origin, root, actor, oracle, xid=xid, reason=result)
    assert revision == (0 if xid is None else 1)
    assert first != last and db.info.backend_pid not in (first.pid, last.pid)
    assert opening == closing and _authority(actor, policy) == authority
    order = json.loads(origin.raw)["payload"]
    q.emit("S26", variant=index + 1, operation=actor.session.operation, actor=asdict(actor.session),
           intent_id=order["intent_id"], key=order["idempotency_key"],
           original=sha256(origin.raw).hexdigest(), input_sha256=sha256(raw).hexdigest(),
           authority=sha256(authority).hexdigest(), result=result, t1_xid=xid, revision=revision,
           policy_writer="UNAVAILABLE" if xid is None else "NOT_REQUESTED",
           readers=[asdict(first), asdict(last)], opening=opening, closing=closing,
           expected_csl=expected, independent_csl="UNKNOWN", o5=["UNKNOWN", "UNKNOWN"])
