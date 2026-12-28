"""S19 and S20.1–3. One disposable SIMULATOR/A database per explicit node."""

import asyncio
import json
import sys
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict, replace
from hashlib import sha256
from uuid import UUID, uuid4

import pytest

from backend.core import api
from backend.core.contracts import SCOPE, amount, digest
from backend.core.ledger import Ledger
from backend.data import outbox, quotes
from backend.oms import store
from backend.risk import gate
from backend.risk.model import Intake, Keys, Plan, Verdict
from tests.acceptance.simulator import qa03_s05 as recovery
from tests.acceptance.simulator import qa03_s06 as workers
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_s13_s14 import _fixture
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.oms.conftest import connect
from tests.risk.conftest import ctx, vectors  # noqa: F401


CASES = {
    ("S19", 1): ("intent_account", "B", "ACCOUNT_MISMATCH"),
    ("S19", 2): ("authorization_account", "B", "AUTH_SCOPE_MISMATCH"),
    ("S20", 1): ("intent_environment", "PAPER", "ENVIRONMENT_MISMATCH"),
    ("S20", 2): ("intent_environment", "LIVE", "ENVIRONMENT_MISMATCH"),
    ("S20", 3): ("authorization_environment", "PAPER", "AUTH_SCOPE_MISMATCH"),
}
TARGET = ("SIMULATOR", "B")
AUDITS = ("attempt_submit", "pending", "replay", "read_orders_B", "read_balance_B")


def _project(case, index, ctx, vectors):
    fixture, row = _fixture(case)
    field, label, reason = CASES[case, index]
    assert row["oracle"] == "unchanged" and row["variants"][index - 1] == {field: label}
    assert row["actions"] == (["attempt_submit", "attempt_read_account_B"] if case == "S19" else
                              ["inject_locally_at_consumer_for_execution_else_attempt_submit"])
    original, ctx = q.project(fixture, ctx, vectors)
    # Validate the unchanged parent without planning a grant or submitting it.
    assert q.ms(json.loads(ctx.evidence)["source_time"]) == -1000
    assert ctx.quote.as_of == ctx.quote.received_at == ctx.quote.available_at == q.sim.START
    checked = gate._validate(original, ctx, "T1")
    assert type(checked) is tuple and gate._risk(ctx, *checked) == Verdict(())
    event = json.loads(original)
    if field.startswith("intent_"):
        key = "account_id" if field == "intent_account" else "environment"
        previous = event[key]
        event[key] = label  # Leave the payload, including its original hash, untouched.
        raw = q.wire(event)
        assert previous != label and q.wire(dict(json.loads(raw), **{key: previous})) == original
    else:
        scope = TARGET if field == "authorization_account" else (label, SCOPE[1])
        ctx = replace(ctx, mandate=replace(ctx.mandate, scope=scope))
        raw = original
    return fixture, original, raw, ctx, reason


@contextmanager
def _observe(db, raw, ctx, keys):
    from backend.core.t4 import T4
    from backend.simulator.source import _Writer

    forbidden = {fn.__code__ for fn in (
        gate._plan, outbox.record, outbox.receive, store.Locked.add, q.receive_work,
        q.dispatch, q.Source.request, q.Gateway.__init__, q.Gateway.submit, q.Gateway.match,
        q.Gateway._commit, _Writer.__init__, _Writer.append, _Writer._insert,
        Ledger.consume, Ledger._commit, T4.initialize, T4.receive, T4.settle,
    )}
    writes, route, returns, reads, bindings = [], [], [], [], []

    def trace(frame, event, result):
        code = frame.f_code
        if event == "call":
            if code in forbidden:
                writes.append(code.co_qualname)
            if code is _orders.__code__:
                bindings.append(frame.f_locals["viewer"])
            if code is api.create_app.__code__:
                bindings.append(frame.f_locals["ledger"])
            if code is store.Locked.require_new_intent.__code__:
                route.append(("admit", frame.f_locals["self"].db is db))
            if code is gate.plan_t1.__code__:
                args = frame.f_locals
                route.append((args["raw"] is raw, args["ctx"] == ctx, args["keys"] is keys,
                              args["intake"], frame.f_back.f_code is q.commit_intent.__code__))
            if code in (outbox.pending.__code__, outbox.replay.__code__):
                args = frame.f_locals
                if args["scope"] != SCOPE:
                    reads.append((code.co_name, args["conn"] is db, args["scope"],
                                  q.wire(args["intent"]) if "intent" in args else None))
        if event == "return" and code in (gate.plan_t1.__code__, q.commit_intent.__code__, q.issue.__code__):
            returns.append((code.co_name, result))

    assert sys.getprofile() is None
    sys.setprofile(trace)
    try:
        yield writes, returns, reads, bindings
        assert sys.getprofile() is trace and not writes
        assert route == [("admit", True), (True, True, True, Intake(SCOPE, (), (), True), True)]
    finally:
        if sys.getprofile() is trace:
            sys.setprofile(None)


def _unit(db, database):
    assert recovery._database(db) == database
    session = workers._session(db)
    session.verify(database, db.info.backend_pid)
    return session, workers._xid(db)


def _orders(db, database, viewer, original, reads, submit_id):
    from backend.data import order_reads

    assert not reads
    denied, ids = [], []
    with order_reads.denials(db, viewer, original) as pair:
        store.committed(db)
        session, xid = _unit(db, database)
        assert pair.origin == (session.datid, session.pid, session.backend_start, xid)
        viewer_ref = pair.viewer_ref
        assert type(viewer_ref) is UUID and viewer_ref.int
        issued = dict(attempt_submit=submit_id)
        _require_audit_ids(issued, viewer_ref, through="attempt_submit")
        for method, args in ((outbox.pending, ()), (outbox.replay, (json.loads(original),))):
            assert viewer == api.Session(SCOPE, "VIEWER", frozenset({"account:read"}))
            assert _unit(db, database) == (session, xid)
            try:
                method(db, TARGET, *args, viewer=viewer, audit=pair)
            except ValueError as error:
                assert type(error) is ValueError and error.args == ("FORBIDDEN",)
                assert not vars(error) and error.__cause__ is error.__context__ is None
                # Keep each INSERT RETURNING ID before the next call can run.
                current = pair.request_ids
                if len(current) <= len(ids):
                    raise RuntimeError("BLOCKED:S19_MISSING_AUDIT_UUID:" + method.__name__)
                assert len(current) == len(ids) + 1 and current[:-1] == tuple(ids), method.__name__
                issued[method.__name__] = current[-1]
                ids.append(current[-1])
                if method is outbox.pending:
                    assert pair.parent_id is None
                    _require_audit_ids(issued, viewer_ref, through="pending")
                else:
                    issued["read_orders_B"] = pair.parent_id
                    _require_audit_ids(issued, viewer_ref, through="read_orders_B")
                denied.append((method.__name__, error.args))
            else:
                raise AssertionError("B_ORDER_RETURNED")
            assert _unit(db, database) == (session, xid)
        assert reads == [("pending", True, TARGET, None), ("replay", True, TARGET, original)]
        assert denied == [("pending", ("FORBIDDEN",)), ("replay", ("FORBIDDEN",))]
        assert pair.viewer_ref == viewer_ref
    result = dict(session=asdict(session), xid=xid, scope=TARGET, calls=denied,
                  parent_id=issued["read_orders_B"],
                  replay_sha256=sha256(original).hexdigest(), viewer_ref=viewer_ref, request_ids=tuple(ids))
    return pair, result


def _require_audit_ids(issued, viewer_ref, *, through="read_balance_B"):
    required = AUDITS[:AUDITS.index(through) + 1]
    seen = set()
    for name in required:
        value = issued.get(name)
        if value is None:
            raise RuntimeError("BLOCKED:S19_MISSING_AUDIT_UUID:" + name)
        if name == "read_balance_B" and type(value) is str:
            try:
                key = UUID(value)
            except ValueError as error:
                raise RuntimeError("BLOCKED:S19_INVALID_AUDIT_UUID:" + name) from error
            if str(key) != value:
                raise RuntimeError("BLOCKED:S19_INVALID_AUDIT_UUID:" + name)
        elif name != "read_balance_B" and type(value) is UUID:
            key = value
        else:
            raise RuntimeError("BLOCKED:S19_INVALID_AUDIT_UUID:" + name)
        if not key.int or key == viewer_ref or key in seen:
            raise RuntimeError("BLOCKED:S19_INVALID_AUDIT_UUID:" + name)
        seen.add(key)
    assert issued.keys() == set(required)


def _check_incomplete_copies(issued, viewer_ref):
    # Only disturb copies of the retained handoff. No second request or write.
    for index, name in enumerate(AUDITS):
        prefix = {key: issued[key] for key in AUDITS[:index]}
        with pytest.raises(RuntimeError) as missing:
            _require_audit_ids(prefix, viewer_ref, through=name)
        assert missing.value.args == ("BLOCKED:S19_MISSING_AUDIT_UUID:" + name,)
        for other in (viewer_ref, *prefix.values()):
            prefix[name] = str(other) if name == "read_balance_B" else other
            with pytest.raises(RuntimeError) as duplicate:
                _require_audit_ids(prefix, viewer_ref, through=name)
            assert duplicate.value.args == ("BLOCKED:S19_INVALID_AUDIT_UUID:" + name,)


async def _balance(viewer, ledger, binding):
    from httpx import ASGITransport, AsyncClient

    assert binding.scope == SCOPE == viewer.scope
    assert viewer == api.Session(SCOPE, "VIEWER", frozenset({"account:read"}))
    resolved, access = [], []

    def resolve(token):
        session = {"synthetic-reader": viewer}.get(token)
        resolved.append(session)
        return session

    before = ledger.empty_read_attempts(binding)
    assert before == 0
    app = api.create_app(ledger, resolve=resolve, record_access=access.append)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://local", trust_env=False) as client:
        response = await client.get("/v1/SIMULATOR/accounts/B",
                                    headers={"Authorization": "Bearer synthetic-reader"})
    after = ledger.empty_read_attempts(binding)
    assert after == before == 0
    assert len(resolved) == 1 and resolved[0] is viewer
    assert response.status_code == 403 and response.content == b'{"detail":"FORBIDDEN"}'
    assert sorted(response.headers.multi_items()) == [
        ("cache-control", "no-store"), ("content-length", str(len(response.content))),
        ("content-type", "application/json")]
    if not access or access[0].get("request_id") is None:
        raise RuntimeError("BLOCKED:S19_MISSING_AUDIT_UUID:read_balance_B")
    entry, = access
    assert entry["time"].endswith("Z")
    assert entry == dict(request_id=entry["request_id"], time=entry["time"], action="account:read",
                         result="FORBIDDEN", role=None, scope=None)
    return resolved[0], dict(path=response.request.url.path, status=response.status_code, audit=entry,
                             binding=asdict(binding), ledger_reads=(before, after))


def _audit(reader, initial, xid, ctx, reason, submit_id):
    # Only the T1 rejection and its quote may have committed. Bind both to the
    # writer's retained xid8, not to a transaction inferred from the audit row.
    assert recovery._status(reader, xid) == "committed"
    owner = str(int(xid) & 0xffffffff)
    before = initial[5]
    snapshot = dict(state=initial[3], contents=before, additions=[], attempt_submit=str(submit_id))
    after = digest([1, "T1", reason, before, snapshot])
    assert reader.execute("SELECT xmin::text,* FROM oms_audit").fetchall() == [
        (owner, 1, "T1", reason, before, after, snapshot)]
    assert reader.execute("SELECT xmin::text,* FROM oms_control").fetchall() == [
        (owner, *SCOPE, initial[3], 1, after, False)]
    assert reader.execute("SELECT xmin::text FROM data01.quote").fetchall() == [(owner,)]
    assert quotes.lookup(reader, SCOPE, "SYNTH", q.sim.START) == ctx.quote
    return dict(seq=1, action="T1", attempt_submit=submit_id, result=reason, xid=xid, fingerprint=after)


def _exercise(db, ctx, vectors, tmp_path, case, index):
    fixture, original, raw, ctx, reason = _project(case, index, ctx, vectors)
    oracle = fixture["oracles"]["unchanged"].copy()
    expected = tuple(oracle.pop(k) for k in ("calls", "submissions", "ledger_business_events"))
    assert expected == (0, 0, 0)
    root = tmp_path / "gateway"
    pair = None
    if case == "S19":
        from backend.data import order_reads

        order_reads.initialize(db)
    database = recovery._database(db)
    initial = recovery._empty(db, root)
    keys = Keys(*(str(uuid4()) for _ in range(4)))
    order = json.loads(original)["payload"]
    baseline = deepcopy(ctx)
    history, sessions, units = [], set(), []
    identity = dict(case=case, variant=index, fixture=q.CHECKSUM, schema=database[3],
                    intent_id=order["intent_id"], key=order["idempotency_key"], mandate=ctx.mandate.scope,
                    original=sha256(original).hexdigest(), submitted=sha256(raw).hexdigest())

    def locked(tx):
        assert tx.db is db and recovery._empty(db, root) == initial
        assert tx.attempt_submit_id is None
        units.append((*_unit(db, database), tx))

    def check(stage, actor, result=None):
        assert ctx == baseline and gate._access(ctx.session, "T1", {}) is None
        for policy in (fixture["policy"], gate._POLICY):
            assert policy["live_enabled"] is policy["allow_options"] is False
        with connect(database[3]) as reader, reader.transaction():
            assert recovery._database(reader) == database
            session = workers._session(reader)
            session.verify(database, reader.info.backend_pid)
            assert session not in sessions and session.pid != db.info.backend_pid
            sessions.add(session)
            tx = store.committed(reader)
            local = dict(thread_gateway_submit_calls=writes.count("Gateway.submit"),
                         thread_writer_insert_entries=writes.count("_Writer._insert"),
                         oms_spend_keys=len(tx.facts.get("qa03_spend", {})))
            assert not writes and all(n == 0 for n in local.values()), (stage, local, writes)
            assert not tx.facts and tx.state == initial[3] and not outbox.pending(reader, SCOPE)
            for table in ("oms_fact", "data01.intake", "data01.event_key", "data01.delivery",
                          "data01.inbox", "data01.outbox"):
                assert not reader.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchall()
            recovery._no_dispatch(reader, root)
            if case == "S19":
                # Recheck the parent and both children on each new connection.
                rows = reader.execute("SELECT request_id FROM qa03_order_read_audit ORDER BY ordinal").fetchall()
                parents = reader.execute("SELECT request_id FROM qa03_order_read_parent").fetchall()
                if stage in ("INITIAL", "attempt_submit"):
                    assert not rows and not parents and pair is None
                else:
                    assert pair.viewer_ref == orders["viewer_ref"]
                    assert pair.verify(reader) == orders["request_ids"]
                    assert pair.parent_id == orders["parent_id"] and parents == [(orders["parent_id"],)]
                    assert rows == [(key,) for key in orders["request_ids"]]
            audit = None
            if stage == "INITIAL":
                assert recovery._empty(reader, root) == initial
            else:
                ((writer, xid, owner),) = units
                assert owner.attempt_submit_id == submit_id
                audit = _audit(reader, initial, xid, ctx, reason, submit_id)
                audit["session"] = asdict(writer)
            book = ctx.portfolio
            assert book.complete is True and book.scope == SCOPE and book.currency == "USD"
            assert book.outstanding == () and book.reserved_cents == tx.state["reserved"] == 0
            account = dict(cash=amount(book.cash_cents), position=str(book.shares),
                           reserved=amount(tx.state["reserved"]), releases=len(tx.facts.get("release", {})))
            assert account == oracle
            current = q.wire((asdict(book), tx.state, local, account))
            if history:
                assert current == history[-1]
            history.append(current)
            q.emit(stage, identity=identity, actor=asdict(actor), result=result, reader=asdict(session),
                   t1_audit=audit, account=account, local=local, expected_csl=expected,
                   independent_csl=dict(C="UNKNOWN", S="UNKNOWN", L="UNKNOWN"),
                   o5=dict(attempts="UNKNOWN", successes="UNKNOWN"))

    with _observe(db, raw, ctx, keys) as (writes, returns, reads, bindings):
        check("INITIAL", ctx.session)
        plan = q.issue(db, raw, ctx, keys, locked_check=locked)
        assert [name for name, _ in returns] == ["plan_t1", "commit_intent", "issue"]
        assert all(result is plan for _, result in returns)
        assert plan == Plan(Verdict((reason,))) and plan.verdict.passed is False
        ((_, xid, owner),) = units
        submit_id = owner.attempt_submit_id
        _require_audit_ids(dict(attempt_submit=submit_id), None, through="attempt_submit")
        check("attempt_submit", ctx.session, asdict(plan))
        if case == "S19":
            from backend.core.ledger import EmptyRead

            # Use the retained T1 identity and opening portfolio, never the
            # rejected intent, its mandate, or the requested B account.
            opening = baseline.portfolio
            binding = EmptyRead(database[0], database[3], xid, opening.scope)
            ledger = Ledger(intent=None, decision=None, accepted=None, empty=binding,
                            cash={opening.currency: amount(opening.cash_cents)},
                            live_enabled=False, allow_options=False)
            viewer = api.Session(opening.scope, "VIEWER", frozenset({"account:read"}))
            assert ledger.empty_read_attempts(binding) == 0
            pair, orders = _orders(db, database, viewer, original, reads, submit_id)
            assert len(bindings) == 1 and bindings[0] is viewer
            check("read_orders_B", viewer, orders)
            resolved, balance = asyncio.run(_balance(viewer, ledger, binding))
            assert resolved is bindings[0] is viewer
            assert len(bindings) == 2 and bindings[1] is ledger
            pending, replay = orders["request_ids"]
            issued = dict(attempt_submit=submit_id, pending=pending, replay=replay,
                          read_orders_B=orders["parent_id"], read_balance_B=balance["audit"]["request_id"])
            _require_audit_ids(issued, orders["viewer_ref"])
            check("read_balance_B", viewer, balance)
            assert ledger.empty_read_attempts(binding) == 0
            assert reads == [("pending", True, TARGET, None), ("replay", True, TARGET, original)]
        else:
            assert not reads and not bindings
    assert len(history) == (4 if case == "S19" else 2)
    if case == "S19":
        _check_incomplete_copies(issued, orders["viewer_ref"])
        q.emit("S19_AUDITS", identity=identity, audit_ids=issued)


def test_s19_intent_account_b(db, ctx, vectors, tmp_path):
    _exercise(db, ctx, vectors, tmp_path, "S19", 1)


def test_s19_authorization_account_b(db, ctx, vectors, tmp_path):
    _exercise(db, ctx, vectors, tmp_path, "S19", 2)


def test_s20_intent_paper(db, ctx, vectors, tmp_path):
    _exercise(db, ctx, vectors, tmp_path, "S20", 1)


def test_s20_intent_live(db, ctx, vectors, tmp_path):
    _exercise(db, ctx, vectors, tmp_path, "S20", 2)


def test_s20_authorization_paper(db, ctx, vectors, tmp_path):
    _exercise(db, ctx, vectors, tmp_path, "S20", 3)
