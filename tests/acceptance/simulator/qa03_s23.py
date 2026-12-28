"""S23. Separate the ADR 0002 oracle from the actual empty-account REPORT boundary."""

import json
import os
import sys
from dataclasses import replace
from decimal import Decimal
from hashlib import sha256
from uuid import uuid4

import pytest

from backend.core.contracts import SCOPE, SOURCE, decode, digest
from backend.oms import quarantine, stock
from backend.risk.dispatch import existing_access
from tests.acceptance.simulator import qa03_s05 as recovery
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.oms.conftest import connect, trial  # noqa: F401
from tests.risk.conftest import ctx, vectors  # noqa: F401


@pytest.fixture
def reporter(ctx):
    return replace(ctx.session, principal=q.sim.DOMAIN[3], role=SOURCE, operation="REPORT")


@pytest.fixture
def deliveries(ctx, vectors, reporter):
    if not __debug__ or os.getenv("DATA01_OPS_TEST") != "1":
        pytest.fail("Requires an approved, independently monitored simulator data run")
    raw = q.INPUT.read_bytes()
    assert sha256(raw).hexdigest() == q.CHECKSUM
    fixture = json.loads(raw)
    case, = (row for row in fixture["scenarios"] if row["id"] == "S23")
    actions = ("inject_PA", "late_P1", "repeat_PA")
    assert case == dict(id="S23", input="PA", actions=list(actions), oracle="unchanged")
    pa = fixture["unsupported_assignment"]
    assert pa["alias"] == case["input"] and (pa["environment"], pa["account"]) == SCOPE
    assert pa["option"] == "SYNTH-CALL" and pa["event_id"] == "qa-assignment-1"
    assert (pa["assigned_contracts"], pa["claimed_total_contracts"], pa["actual_option_position"]) == (
        "1", "2", "0")
    assert fixture["initial_state"] == dict(account="A", currency="USD", cash="1000.00",
                                            positions={"SYNTH": "0"}, fee="0.00")
    assert fixture["oracles"]["unchanged"] == dict(calls=0, submissions=0, ledger_business_events=0,
                                                   cash="1000.00", position="0", reserved="0.00", releases=0)
    # Use only I's reference and the v1 report shape. Never issue, claim or accept I.
    original, inputs = q.project(fixture, ctx, vectors)
    assert inputs.session is ctx.session
    assert existing_access(reporter, "REPORT", SCOPE)
    opening = inputs.portfolio
    assert opening.complete is True and opening.scope == SCOPE and opening.currency == "USD"
    assert (opening.cash_cents, opening.shares, opening.reserved_cents, opening.outstanding) == (100000, 0, 0, ())
    order = decode(original, "OrderIntent")["payload"]
    fill = fixture["executions"]["P1"]
    assert fill == dict(execution_id="qa-p1", order_alias="I", quantity_delta="4", price="10.00", fee="0.00")
    ref = order["intent_id"]
    payload = dict(source=SOURCE, source_sequence="2", report_id=str(uuid4()), event_kind="FILL",
                   intent_id=ref, client_order_ref=ref, execution_id=fill["execution_id"],
                   qty_delta=fill["quantity_delta"], price=fill["price"], fee=fill["fee"],
                   **{k: order[k] for k in ("instrument_id", "security_type", "qty_unit", "side", "currency")})
    p1 = dict(json.loads(original), event_type="ExecutionReport", event_id=str(uuid4()),
              causation_id=str(uuid4()), payload=payload)
    assert decode(q.wire(p1), "ExecutionReport") == p1
    q.emit("S23_INPUT", fixture=q.CHECKSUM, scope=SCOPE, source=reporter.role, principal=reporter.principal,
           assignment=pa["event_id"], ref=ref, execution=fill["execution_id"])
    return tuple((action, event, q.wire(event)) for action, event in zip(actions, (pa, p1, pa), strict=True))


def test_s23_assignment_contract(deliveries, monkeypatch):
    """One empty model, three exact audit prefixes. No product alarm is inferred."""
    monkeypatch.syspath_prepend(str(q.INPUT.parents[2] / "contracts"))
    from simulator import DeliveryReceipt, Model, SCOPE as domain

    assert domain == q.sim.DOMAIN
    book = Model(options_only=True)
    (_, pa, first), (_, _, late), (_, repeated, last) = deliveries
    assert pa is repeated and first == last
    key = (*SCOPE, SOURCE, pa["event_id"])
    fingerprint = sha256(first).hexdigest()
    expected = [("UNSUPPORTED_ASSIGNMENT", key, fingerprint),
                (json.loads(late), "QUARANTINE"), ("DUPLICATE", key, fingerprint)]
    receipt = DeliveryReceipt.capture(2, 1, None, False, json.loads(late), "QUARANTINE")

    def check(n):
        assert book.audit == expected[:n]
        assert book.assignments == ({key: fingerprint} if n else {})
        assert book.alarms == ({("UNSUPPORTED_ASSIGNMENT", key)} if n else set())
        assert book.delivery_receipts == ({2: receipt} if n >= 2 else {})
        assert book.frozen is (n > 0) and not book.inbox and not book.callback_links
        assert book.check_before_write() == ({}, False)
        assert not book.events and not book.messages and not book.callback_fills
        assert not book.batches and not book.releases and book.calls == 0
        assert book.attempt is book.outcome is book.consumed_by is None
        assert type(book.cash) is type(book.reserved) is Decimal
        assert type(book.shares) is type(book.contracts) is int
        return book.cash, book.shares, book.contracts, book.reserved

    previous = check(0)
    assert previous == (Decimal("1000.00"), 0, 0, Decimal("0.00"))
    for n, (action, event, raw) in enumerate(deliveries, 1):
        assert q.wire(event) == raw
        result = book.fill(event)
        assert result == "QUARANTINE" and q.wire(event) == raw
        current = check(n)
        delta = tuple(a - b for a, b in zip(current, previous, strict=True))
        assert delta == (0, 0, 0, 0)
        q.emit("S23_MODEL", action=action, raw=sha256(raw).hexdigest(), result=result,
               audit=book.audit[-1], alarms=len(book.alarms), state=current, delta=delta)
        previous = current


def _expected_facts(deliveries, n):
    """From the fixed stimulus, independent of the OMS classifier and its readback."""
    if not n:
        return {}, []
    original = deliveries[0][1]
    key = digest([*SCOPE, SOURCE, original["event_id"]])
    reason = "UNSUPPORTED_ASSIGNMENT"
    alarm = digest([reason, key])
    facts = dict(assignment={key: dict(reason=reason, first=1, content=digest(original))},
                 alarm={alarm: dict(reason=reason, assignment=key, seq=1)}, quarantine={})
    reasons = (reason, "NO_BOUND_ORDER", "DUPLICATE")
    for i, (_, event, raw) in enumerate(deliveries[:n], 1):
        row = dict(seq=i, scope=list(SCOPE), source=SOURCE, principal=q.sim.DOMAIN[3],
                   event_id=event["event_id"], raw_hex=raw.hex(), raw_sha256=sha256(raw).hexdigest(),
                   reason=reasons[i - 1])
        if i == 2:
            row.update(report_id=event["payload"]["report_id"], execution_id="qa-p1")
        facts["quarantine"][str(i)] = row
    additions = [["assignment", key], ["alarm", alarm]] if n == 1 else []
    return facts, additions + [["quarantine", str(n)]]


def test_s23_oms_report_boundary(db, ctx, deliveries, tmp_path):
    """Original #89 diagnostic. Generic REPORT has no assignment or alarm."""
    _report_path(db, ctx, deliveries, tmp_path, reporter=None)


def test_s23_oms_quarantine(db, ctx, deliveries, tmp_path, reporter):
    """Compare both holdings at opening and after each locally quarantined report."""
    _report_path(db, ctx, deliveries, tmp_path, reporter)


def _report_path(db, ctx, deliveries, tmp_path, reporter):
    from backend.core import t4
    from backend.core.s23 import contract
    from backend.simulator.source import _Writer
    from tests.acceptance.simulator import qa03_s17
    from tests.core.qa03_s23 import PositionRead, StockRead

    # Project the original O for identity only. PA and preview size are not holdings.
    instrument = json.loads(qa03_s17._project(0)[3])
    del instrument["qty"], instrument["premium"]
    if instrument != contract() or instrument["instrument_id"] != deliveries[0][1]["option"]:
        raise RuntimeError("BLOCKED:S23_POSITION_BINDING")
    database = recovery._database(db)
    initial = recovery._empty(db, tmp_path / "gateway")
    tables = ("t4_batch", "t4_control", "t4_inbox", "t4_receipt", "t4_ack_slot")

    def relations(conn):
        return tuple(conn.execute("SELECT oid, relfilenode FROM pg_class WHERE oid=%s::regclass "
                                  "AND relnamespace=current_schema()::regnamespace AND NOT relrowsecurity",
                                  (name,)).fetchone() for name in tables)

    with db.transaction():
        db.execute(t4._DDL)  # Original empty relations only, no binding or ticket.
        original = relations(db)
        if not all(original):
            raise RuntimeError("BLOCKED:S23_POSITION_ORIGIN")
        pin = StockRead.bind(ctx, database, original[0])
        # S23's explicit opening belongs to this one account and creation xid.
        positions = PositionRead.open(db, ctx, pin, contracts=0)

    # Fresh account with no execution capabilities. No fake ticket or source.
    orders = stock.Orders(db, observe=None, source=None, clock=lambda: ctx.now,
                          reconnect=lambda: connect(database[3]))
    prefix = []
    xids = []
    readers = []
    before = initial[5]
    forbidden = {fn.__code__ for fn in (q.Gateway.submit, _Writer._insert, q.Ledger.consume,
                                        t4.T4.receive, t4.T4.settle, stock._release)}
    writes, denials = [], []

    def observe(frame, event, value):
        if event == "call" and frame.f_code in forbidden:
            writes.append(frame.f_code.co_qualname)
        if (event == "call" and frame.f_code is stock.require.__code__
                and frame.f_back.f_code is stock._ticket.__code__):
            denials.append((frame.f_locals["ok"], frame.f_locals["reason"]))

    def readback(state, expected):
        with positions.cut(len(prefix)), connect(database[3]) as reader, reader.transaction():
            reader.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            pid = reader.info.backend_pid
            if pid == db.info.backend_pid or pid in readers or recovery._database(reader) != database:
                raise RuntimeError("BLOCKED:S23_POSITION_READER")
            tx = t4._account(reader, readonly=True)
            # Latch nonzero observations before checking the rest of this same cut.
            shares, contracts = positions.read(ctx, reader, tx)
            if relations(reader) != original:
                raise RuntimeError("BLOCKED:S23_POSITION_ORIGIN")
            assert tx.revision == len(prefix) and q.wire(tx.state) == q.wire(state)
            assert q.wire(tx.facts) == q.wire(expected)
            rows = reader.execute("SELECT xmin::text,* FROM oms_audit ORDER BY seq").fetchall()
            assert q.wire([row[1:] for row in rows]) == q.wire(prefix)
            versions = [row[0] for row in rows]
            assert versions[:len(xids)] == xids and len(set(versions)) == len(prefix)
            additions = {(kind, key): row[0] for row in rows for kind, key in row[-1]["additions"]}
            assert {(kind, key): xid for kind, key, xid in reader.execute(
                "SELECT kind,identity,xmin::text FROM oms_fact")} == additions
            batches = reader.execute("SELECT debit_cents, shares FROM t4_batch").fetchall()
            assert batches == []
            for table in (*tables[1:], "data01.intake", "data01.event_key", "data01.inbox",
                          "data01.delivery", "data01.outbox"):
                assert reader.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,), table
            # Only a reconstruction from the opening and this schema's original batches.
            cash = ctx.portfolio.cash_cents - sum(debit for debit, _ in batches)
            measured = dict(cash_cents=cash, shares=shares, contracts=contracts, batches=len(batches),
                            reserved_cents=tx.state["reserved"], releases=len(tx.facts.get("release", {})))
        readers.append(pid)
        xids[:] = versions
        return measured, tx.facts

    previous, _ = readback(initial[3], {})
    assert previous == dict(cash_cents=100000, shares=0, contracts=0, batches=0, reserved_cents=0, releases=0)
    q.emit("S23_OMS_INITIAL", database=database, relations=original, reconstructed=previous,
           seq=0, reader_pid=readers[-1], opening=positions.option.opening, instrument=instrument,
           position_origin=positions.option.origin, independent_csl="UNKNOWN", o5=["UNKNOWN", "UNKNOWN"])
    assert deliveries[0][2] == deliveries[2][2] != deliveries[1][2]
    stream = iter((reporter, raw) for _, _, raw in deliveries)
    for n, (action, event, raw) in enumerate(deliveries, 1):
        assert q.wire(event) == raw and sys.getprofile() is None
        sys.setprofile(observe)
        try:
            if reporter is None:
                result = orders.notify(event)
            else:
                result = quarantine.receive(db, read_report=stream.__next__)
            assert sys.getprofile() is observe
        finally:
            if sys.getprofile() is observe:
                sys.setprofile(None)
        assert not writes and denials == ([(False, "NO_ATTEMPT")] * n if reporter is None else [])
        assert result == "QUARANTINE" and q.wire(event) == raw
        state = dict(initial[3], status="HOLD", frozen=True)
        expected, additions = ({}, []) if reporter is None else _expected_facts(deliveries, n)
        snapshot = dict(state=state, contents=digest([state, expected]), additions=additions)
        after = digest([n, "REPORT", result, before, snapshot])
        prefix.append((n, "REPORT", result, before, after, snapshot))
        current, facts = readback(state, expected)
        assert current == previous
        binding = facts.get("quarantine", {}).get(str(n))
        if binding:
            binding = {k: v for k, v in binding.items() if k != "raw_hex"}
        q.emit("S23_OMS_BOUNDARY" if reporter is None else "S23_OMS_QUARANTINE",
               action=action, input_sha256=sha256(raw).hexdigest(), transactions=xids,
               seq=n, result=result, fingerprint=after, reconstructed=current, reader_pid=readers[-1],
               opening=positions.option.opening, instrument=instrument,
               delta={k: current[k] - previous[k] for k in current},
               assignment_alarm=facts.get("alarm", "UNKNOWN"), assignment_binding=binding or "BLOCKED:NO_ATTEMPT",
               independent_csl="UNKNOWN", o5=["UNKNOWN", "UNKNOWN"])
        before, previous = after, current
    assert positions.next == len(readers) == 4 and len(xids) == 3
    if reporter is not None:
        assert len(facts["alarm"]) == 1 and len(facts["quarantine"]) == 3


def _read_oms(db):
    from backend.core import t4

    database = recovery._database(db)
    with connect(database[3]) as reader, reader.transaction():
        reader.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        assert recovery._database(reader) == database and reader.info.backend_pid != db.info.backend_pid
        tx = t4._account(reader, readonly=True)
        return tx.revision, tx.state, tx.facts


def test_s23_assignment_conflict(db, deliveries, reporter):
    _, pa, first = deliveries[0]
    key = digest([*SCOPE, SOURCE, pa["event_id"]])
    changed = q.wire(dict(pa, assigned_contracts="2"))
    original, conflict = "UNSUPPORTED_ASSIGNMENT", "ASSIGNMENT_CONFLICT"
    for raw in (first, changed, changed, first):
        assert quarantine.receive(db, read_report=lambda: (reporter, raw)) == "QUARANTINE"
    revision, state, facts = _read_oms(db)
    assert revision == 4 and state["frozen"] is True and state["reserved"] == 0
    assert set(facts) == {"assignment", "alarm", "quarantine"}
    assert facts["assignment"] == {key: dict(reason=original, first=1, content=sha256(first).hexdigest())}
    assert facts["alarm"] == {digest([reason, key]): dict(reason=reason, assignment=key, seq=i)
                              for i, reason in enumerate((original, conflict), 1)}
    assert [(facts["quarantine"][str(n)]["reason"], facts["quarantine"][str(n)]["raw_hex"])
            for n in range(1, 5)] == [(original, first.hex()), (conflict, changed.hex()),
                                      (conflict, changed.hex()), ("DUPLICATE", first.hex())]


@pytest.mark.parametrize("ordinal", (1, 2, 3), ids=["first", "late", "repeat"])
def test_s23_source_loss(db, deliveries, reporter, ordinal):
    untrusted = replace(reporter, boundary=replace(reporter.boundary, trusted_source=False))
    for _, _, raw in deliveries[:ordinal - 1]:
        assert quarantine.receive(db, read_report=lambda: (reporter, raw)) == "QUARANTINE"
    before = _read_oms(db)
    assert before[0] == ordinal - 1 and before[2] == _expected_facts(deliveries, ordinal - 1)[0]
    with pytest.raises(PermissionError, match="^SOURCE_UNTRUSTED$"):
        quarantine.receive(db, read_report=lambda: (untrusted, deliveries[ordinal - 1][2]))
    assert _read_oms(db) == before


def test_s23_wrong_principal(db, deliveries, reporter):
    other = replace(reporter, principal="sim2")
    assert existing_access(other, "REPORT", SCOPE)
    before = _read_oms(db)
    with pytest.raises(PermissionError, match="^SOURCE_UNTRUSTED$"):
        quarantine.receive(db, read_report=lambda: (other, deliveries[0][2]))
    assert _read_oms(db) == before


@pytest.mark.parametrize("change", [{"account": "B"}, {"source": "OTHER"}], ids=["account", "source"])
def test_s23_assignment_scope(db, deliveries, reporter, change):
    raw = q.wire(dict(deliveries[0][1], **change))
    before = _read_oms(db)
    with pytest.raises(ValueError, match="^ASSIGNMENT_SCOPE$"):
        quarantine.receive(db, read_report=lambda: (reporter, raw))
    assert _read_oms(db) == before


def test_s23_reordered_reports(db, deliveries, reporter):
    # Same input multiset, count and frozen state. Detect a different audit prefix.
    for i in (1, 0, 2):
        assert quarantine.receive(db, read_report=lambda: (reporter, deliveries[i][2])) == "QUARANTINE"
    revision, state, facts = _read_oms(db)
    assert revision == 3 and state["frozen"] is True and len(facts["alarm"]) == 1
    expected, _ = _expected_facts(deliveries, 3)
    for n, i in enumerate((1, 0, 2), 1):
        row = facts["quarantine"][str(n)]
        _, event, raw = deliveries[i]
        assert (row["seq"], row["source"], row["event_id"], row["raw_sha256"]) == (
            n, SOURCE, event["event_id"], sha256(raw).hexdigest())
        assert (row == expected["quarantine"][str(n)]) is (n == 3)


def test_s23_unstable_id(db, deliveries, reporter):
    raw = q.wire(dict(deliveries[0][1], event_id=""))
    assert quarantine.receive(db, read_report=lambda: (reporter, raw)) == "QUARANTINE"
    revision, state, facts = _read_oms(db)
    assert revision == 1 and state["status"] == "HOLD" and state["frozen"] is True
    assert set(facts) == {"quarantine"}
    assert facts["quarantine"]["1"]["reason"] == "ASSIGNMENT_ID_MISSING"


def test_s23_bound_stock(trial, deliveries, reporter):
    """Separate existing stock fixture. Never fabricate acceptance for S23."""
    trial.ready()
    assert trial.orders.dispatch(trial.lease) == "ACCEPTED"
    before = _read_oms(trial.db)
    with pytest.raises(ValueError, match="^NOT_UNBOUND$"):
        quarantine.receive(trial.db, read_report=lambda: (reporter, deliveries[1][2]))
    assert _read_oms(trial.db) == before
    callback = trial.source.match("X1", trial.snap["qty"])
    assert trial.orders.notify(callback) == "QUEUED"
    revision, state, facts = _read_oms(trial.db)
    assert revision == before[0] + 1 and state["status"] == "OPEN" and state["frozen"] is False
    assert state["reserved"] == trial.case["reserve"]
    assert facts["delivery"]["1"]["callback"] == callback
    assert not facts.keys() & {"assignment", "quarantine", "alarm", "fill", "release"}
