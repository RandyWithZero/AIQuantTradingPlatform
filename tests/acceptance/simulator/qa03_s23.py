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
from backend.oms import stock
from backend.risk.dispatch import existing_access
from tests.acceptance.simulator import qa03_s05 as recovery
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.oms.conftest import connect
from tests.risk.conftest import ctx, vectors  # noqa: F401


@pytest.fixture
def deliveries(ctx, vectors):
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
    reporter = replace(inputs.session, principal=q.sim.DOMAIN[3], role=SOURCE, operation="REPORT")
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


def test_s23_oms_report_boundary(db, ctx, deliveries, tmp_path):
    """Diagnostic only. Generic REPORT rows have no assignment key or alarm receipt."""
    from backend.core import t4
    from backend.simulator.source import _Writer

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
        assert all(original)

    # Fresh account with no execution capabilities. No fake ticket or source.
    orders = stock.Orders(db, observe=None, source=None, clock=lambda: ctx.now,
                          reconnect=lambda: connect(database[3]))
    prefix = []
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

    def readback(state):
        with connect(database[3]) as reader, reader.transaction():
            reader.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            assert recovery._database(reader) == database and relations(reader) == original
            assert reader.info.backend_pid != db.info.backend_pid
            tx = t4._account(reader, readonly=True)
            assert tx.revision == len(prefix) and tx.facts == {} and q.wire(tx.state) == q.wire(state)
            assert reader.execute("SELECT * FROM oms_audit ORDER BY seq").fetchall() == prefix
            batches = reader.execute("SELECT debit_cents, shares FROM t4_batch").fetchall()
            assert batches == []
            for table in (*tables[1:], "data01.intake", "data01.event_key", "data01.inbox",
                          "data01.delivery", "data01.outbox"):
                assert reader.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,), table
            # Only a reconstruction from the opening and this schema's original batches.
            cash = ctx.portfolio.cash_cents - sum(debit for debit, _ in batches)
            shares = ctx.portfolio.shares + sum(qty for _, qty in batches)
            return dict(cash_cents=cash, shares=shares, batches=len(batches),
                        reserved_cents=tx.state["reserved"], releases=len(tx.facts.get("release", {})))

    previous = readback(initial[3])
    assert previous == dict(cash_cents=100000, shares=0, batches=0, reserved_cents=0, releases=0)
    q.emit("S23_OMS_INITIAL", database=database, relations=original, reconstructed=previous)
    for n, (action, event, raw) in enumerate(deliveries, 1):
        assert q.wire(event) == raw and sys.getprofile() is None
        sys.setprofile(observe)
        try:
            result = orders.notify(event)
            assert sys.getprofile() is observe
        finally:
            if sys.getprofile() is observe:
                sys.setprofile(None)
        assert not writes and denials == [(False, "NO_ATTEMPT")] * n
        assert result == "QUARANTINE" and q.wire(event) == raw
        state = dict(initial[3], status="HOLD", frozen=True)
        snapshot = dict(state=state, contents=digest([state, {}]), additions=[])
        after = digest([n, "REPORT", result, before, snapshot])
        prefix.append((n, "REPORT", result, before, after, snapshot))
        current = readback(state)
        assert current == previous
        q.emit("S23_OMS_BOUNDARY", action=action, input_sha256=sha256(raw).hexdigest(),
               seq=n, result=result, fingerprint=after, reconstructed=current, option_position="UNKNOWN",
               assignment_alarm="UNKNOWN", assignment_binding="BLOCKED:NO_ATTEMPT",
               independent_csl="UNKNOWN", o5=["UNKNOWN", "UNKNOWN"])
        before, previous = after, current
