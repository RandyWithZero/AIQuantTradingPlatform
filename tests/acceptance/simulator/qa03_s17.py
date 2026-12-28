"""QA-03 option refusals. Each explicit node requires a fresh, monitored Ops database."""

import json
import sys
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from jsonschema import Draft202012Validator, FormatChecker

from backend.core.contracts import SCOPE, amount
from backend.core.ledger import Ledger
from backend.data import outbox
from backend.oms import store
from backend.options import chain
from backend.risk import gate
from backend.risk.model import Keys, Plan, Verdict
from tests.acceptance.simulator import qa03_s05 as recovery
from tests.acceptance.simulator import qa03_s06 as workers
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.oms.conftest import connect
from tests.risk.conftest import as_preview, ctx, vectors  # noqa: F401


M = "OPTION_MULTIPLIER_INVALID"
D = "OPTION_DELIVERABLE_INVALID"
EXPECTED = (
    (None, ("OPTIONS_DISABLED",)),
    (("multiplier:required",), (M,)),
    (("deliverable:required",), (D,)),
    (("multiplier:required", "deliverable:required"), (M, D)),
    (("multiplier:pattern",), (M,)),
    (("multiplier:pattern",), (M,)),
    (("deliverable.instrument_id:required", "deliverable.qty:required", "deliverable.qty_unit:required"), (D,)),
)


def _project(index):
    data = q.INPUT.read_bytes()
    assert sha256(data).hexdigest() == q.CHECKSUM
    qa = json.loads(data)
    row, = (s for s in qa["scenarios"] if s["id"] == ("S18" if index else "S17"))
    value = deepcopy(qa["disabled_option"])
    if index:
        change = row["variants"][index - 1].copy()
        for key in change.pop("remove", ()):
            del value[key]
        value.update(change)
    original = q.wire(value)
    alias = value.pop("alias")
    assert alias == row["input"] == "O" and row["oracle"] == "unchanged"
    value.update(security_type="OPTION", instrument_id=value.pop("instrument"),
                 qty=value.pop("quantity"), qty_unit="CONTRACT")
    delivery = value.get("deliverable")
    if delivery:  # Preserve the difference between omission and an empty object.
        delivery.update(instrument_id=delivery.pop("instrument"), qty=delivery.pop("quantity"), qty_unit="SHARE")
    assert "intent_id" not in value and "idempotency_key" not in value
    return qa, row, original, q.wire(value)


def _structure(raw):
    schema = (Path(__file__).resolve().parents[3] / "contracts/v1/option-preview.schema.json").read_bytes()
    assert sha256(schema).hexdigest() == "a5d21badb5fcd1f86d8e4b3a016e8189071270298f1e8eeb5bfb0d14ae9bd39a"
    validator = Draft202012Validator(json.loads(schema), format_checker=FormatChecker())
    defects = set()
    for error in validator.iter_errors(json.loads(raw)):
        path = tuple(error.absolute_path)
        if error.validator == "required":
            for key in error.validator_value:
                if key not in error.instance:
                    defects.add(".".join((*path, key)) + ":required")
        else:
            defects.add(".".join(path) + ":" + error.validator)
    return tuple(sorted(defects, key=lambda item: (not item.startswith("multiplier:"), item)))


@contextmanager
def _observe(raw, preview, ctx):
    """Current-thread entry and write calls only. O5 remains external."""
    from backend.core.t4 import T4
    from backend.simulator.source import _Writer

    blocked = {f.__code__ for f in (
        q.commit_intent, q.receive_work, outbox.record, outbox.receive, store.Locked.add,
        q.dispatch, q.Source.request,
        q.Gateway.__init__, q.Gateway.submit, q.Gateway.match, q.Gateway._commit,
        _Writer.__init__, _Writer.append, _Writer._insert,
        Ledger.consume, Ledger._commit, T4.initialize, T4.receive, T4.settle,
    )}
    entries = {_structure.__code__: "pure_schema_validation", gate.preview.__code__: "preview",
               q.issue.__code__: "attempt_submit"}
    calls, writes, options = [], [], []
    route, returned = [], []

    def trace(frame, event, arg):
        code = frame.f_code
        if event == "call":
            if code in entries:
                calls.append((entries[code], frame.f_locals["raw"] is raw))
            if code is store.Locked.require_new_intent.__code__:
                route.append("admit")
            if code is gate.plan_t1.__code__:
                args = frame.f_locals
                route.append(("risk", frame.f_back.f_code is q.issue.__code__,
                              args["raw"] is raw, args["ctx"] is ctx))
            if code is chain.preview_option.__code__:
                args = frame.f_locals
                options.append((calls[-1][0], q.wire(args["value"]), args["context"], args["as_of"]))
            if code in blocked:
                writes.append(code.co_qualname)
        elif event == "return" and code in (gate.plan_t1.__code__, q.issue.__code__):
            returned.append((code.co_name, arg))

    assert sys.getprofile() is None
    sys.setprofile(trace)
    try:
        yield calls, writes, returned
        assert sys.getprofile() is trace
        assert route == ["admit", ("risk", True, True, True)]
        assert options == [("preview", raw, preview.session.boundary, preview.now),
                           ("attempt_submit", raw, ctx.session.boundary, ctx.now)]
    finally:
        if sys.getprofile() is trace:
            sys.setprofile(None)


def _submit(db, database, control, root, raw, ctx, keys):
    units = []

    def locked(tx):
        assert tx.db is db and recovery._database(db) == database
        assert q.wire(recovery._empty(db, root)) == control
        session = workers._session(db)
        session.verify(database, db.info.backend_pid)
        units.append(workers._xid(db))

    plan = q.issue(db, raw, ctx, keys, locked_check=locked)
    xid, = units
    assert recovery._status(db, xid) == "committed"
    return plan, xid


def _exercise(db, ctx, preview, tmp_path, index):
    qa, row, original, raw = _project(index)
    root = tmp_path / "gateway"
    database = recovery._database(db)
    control = q.wire(recovery._empty(db, root))
    keys = Keys(*(str(uuid4()) for _ in range(4)))
    policy = qa["policy"]
    assert (policy["environment"], policy["allowed_account"]) == SCOPE
    assert q.ms(qa["clock_utc"]) == q.ms(ctx.now) == q.ms(preview.now) == 0
    assert qa["initial_state"] == dict(account=SCOPE[1], currency="USD", cash="1000.00",
                                       positions={"SYNTH": "0"}, fee="0.00")
    assert ctx.frozen is ctx.revoked is ctx.kill_switch is False
    assert gate._POLICY == chain._POLICY and ctx.mandate.policy_hash == gate._POLICY_HASH
    assert preview.session is not ctx.session and ctx.session.principal == preview.session.principal
    initial = deepcopy((ctx, preview))
    identity = (database[3], row["id"], index, sha256(original).hexdigest(), sha256(raw).hexdigest())
    history, readers = [], set()
    expected_account = qa["oracles"][row["oracle"]].copy()
    expected_csl = tuple(expected_account.pop(k) for k in ("calls", "submissions", "ledger_business_events"))
    assert expected_csl == (0, 0, 0)

    def check(stage, result=None, xid=None):
        assert (ctx, preview) == initial
        for actor, action in ((ctx.session, "T1"), (preview.session, "PREVIEW")):
            assert (actor.role, actor.operation) == ("RISK", action)
            assert gate._access(actor, action, {}) is None
            assert actor.boundary.live_enabled is actor.boundary.allow_options is False
        for config in (policy, gate._POLICY, chain._POLICY):
            assert config["live_enabled"] is config["allow_options"] is False
        with connect(database[3]) as reader, reader.transaction():
            assert recovery._database(reader) == database
            session = workers._session(reader)
            session.verify(database, reader.info.backend_pid)
            assert session not in readers and session.pid != db.info.backend_pid
            readers.add(session)
            tx = store.committed(reader)
            local = dict(thread_gateway_submit_calls=writes.count("Gateway.submit"),
                         thread_writer_insert_entries=writes.count("_Writer._insert"),
                         oms_spend_keys=len(tx.facts.get("qa03_spend", {})))
            assert all(n == 0 for n in local.values()) and not writes, (stage, local, writes)
            assert q.wire(recovery._empty(reader, root)) == control
            assert not tx.facts and tx.revision == 0 and not outbox.pending(reader, SCOPE)
            book = ctx.portfolio
            assert book.complete is True and book.scope == SCOPE and book.currency == "USD"
            assert book.outstanding == () and book.reserved_cents == tx.state["reserved"] == 0
            account = dict(cash=amount(book.cash_cents), position=str(book.shares),
                           reserved=amount(tx.state["reserved"]), releases=len(tx.facts.get("release", {})))
            assert account == expected_account
            current = q.wire((asdict(book), tx.state, account, local))
            if history:
                assert current == history[-1]
            history.append(current)
            q.emit(stage, identity=identity, fixture=q.CHECKSUM, reader=asdict(session), t1_xid=xid,
                   actors=[asdict(preview.session), asdict(ctx.session)], result=result, account=account,
                   actions=list(calls), control=json.loads(control), policy=gate._POLICY_HASH, local=local,
                   expected_csl=expected_csl, independent_csl=dict(C="UNKNOWN", S="UNKNOWN", L="UNKNOWN"),
                   o5=dict(attempts="UNKNOWN", successes="UNKNOWN"))

    with _observe(raw, preview, ctx) as (calls, writes, returned):
        check("INITIAL")
        defects = None
        if index:
            defects = _structure(raw)
            check("pure_schema_validation", defects)
        verdict = gate.preview(raw, preview)
        check("preview", asdict(verdict))
        plan, xid = _submit(db, database, control, root, raw, ctx, keys)
        check("attempt_submit", asdict(plan), xid)
        assert not writes

    # A structural rejection must never skip either real risk entry.
    assert calls == [(action, True) for action in row["actions"]]
    assert [name for name, _ in returned] == ["plan_t1", "issue"]
    assert returned[0][1] is returned[1][1] is plan
    assert len(history) == len(row["actions"]) + 1
    expected, reasons = EXPECTED[index]
    assert defects == expected
    assert verdict == Verdict(reasons) and verdict.primary == reasons[0] and verdict.passed is False
    assert plan == Plan(Verdict(reasons)) and plan.verdict.passed is False
    assert plan.verdict.reasons == reasons and plan.verdict.primary == reasons[0]


def test_s17_complete_disabled(db, ctx, as_preview, tmp_path):
    _exercise(db, ctx, as_preview(ctx), tmp_path, 0)


def test_s18_missing_multiplier(db, ctx, as_preview, tmp_path):
    _exercise(db, ctx, as_preview(ctx), tmp_path, 1)


def test_s18_missing_deliverable(db, ctx, as_preview, tmp_path):
    _exercise(db, ctx, as_preview(ctx), tmp_path, 2)


def test_s18_missing_both(db, ctx, as_preview, tmp_path):
    _exercise(db, ctx, as_preview(ctx), tmp_path, 3)


def test_s18_zero_multiplier(db, ctx, as_preview, tmp_path):
    _exercise(db, ctx, as_preview(ctx), tmp_path, 4)


def test_s18_negative_multiplier(db, ctx, as_preview, tmp_path):
    _exercise(db, ctx, as_preview(ctx), tmp_path, 5)


def test_s18_empty_deliverable(db, ctx, as_preview, tmp_path):
    _exercise(db, ctx, as_preview(ctx), tmp_path, 6)
