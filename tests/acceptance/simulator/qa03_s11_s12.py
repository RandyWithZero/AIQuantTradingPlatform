"""Two immutable fills on one mapped order. Instance receipts are not consumption ACKs."""

import json
from contextlib import ExitStack
from dataclasses import asdict, replace
from decimal import Decimal
from hashlib import sha256
from uuid import uuid4

import pytest

from backend.core.contracts import SCOPE, SOURCE, decode, digest
from backend.core.ledger import HistoryError
from backend.core.t4 import T4
from backend.oms import store
from backend.risk.dispatch import existing_access
from backend.risk.model import Keys
from backend.simulator.gateway import Callback
from tests.acceptance.simulator import qa03_s05 as recovery
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.oms.conftest import connect
from tests.risk.conftest import ctx, vectors  # noqa: F401


NAMES = ("old_ack", "P1", "old_partial_status", "P2", "confirm_filled")
POSITIONS = (7, 8, 8, 9, 10)
ORDER = {"S11": (2, 2, 4, 4, 2), "S12": (4, 1, 2, 5, 3)}
RESULTS = {
    "S11": ("BOOKED", "DUPLICATE", "BOOKED", "DUPLICATE", "DUPLICATE"),
    "S12": ("BOOKED", "STATUS", "BOOKED", "STATUS", "STATUS"),
}


def _originals(source, ticket, qa):
    for alias, key, quantity in (("P1", "qa-p1", 4), ("P2", "qa-p2", 6)):
        part = qa["executions"][alias]
        assert part == dict(order_alias="I", execution_id=key, quantity_delta=str(quantity),
                            price="10.00", fee="0.00")
        source.request("match_part", (key, quantity, part["price"]))
        cut = source.cut
        streams = q.project_source(cut.records, 10)
        assert streams["positions"] == [["SYNTH", 4 if alias == "P1" else 10]]
        assert streams["balances"] == [["USD", "960.00" if alias == "P1" else "900.00"]]
    assert cut.checkpoint.revision == 3 and len(cut.records) == 10
    assert len(cut.callbacks) == 5 and cut.callbacks[0] == cut.outcome.response
    assert [r["kind"] for r in cut.records[6:]] == ["OUTCOME", "MATCH", "MATCH", "STATUS"]
    assert len(streams["outcomes"]) == 1 and len(streams["fills"]) == 2
    order, = streams["orders"]
    assert order["ref"] == ticket.ref and order["order"] == cut.outcome.order_id
    assert (order["status"], order["status_at"], order["leaves"]) == ("FILLED", 10, 0)
    decision = json.loads(source.origin.decision)
    ids = []
    for seq, cb in enumerate(cut.callbacks, 1):
        assert type(cb) is Callback and type(cb.raw) is bytes
        assert type(cb.position) is int and cb.position == POSITIONS[seq - 1]
        event = decode(cb.raw, "ExecutionReport")
        p = event["payload"]
        assert event["causation_id"] == decision["event_id"] == ticket.grant.decision_event
        assert event["trace_id"] == decision["trace_id"]
        assert event["correlation_id"] == decision["correlation_id"]
        assert p["source_sequence"] == str(seq) and p["source"] == SOURCE
        assert p["intent_id"] == p["client_order_ref"] == ticket.ref
        ids.append((cb.callback_id, event["event_id"], p["report_id"]))
        if seq in (2, 4):
            part = qa["executions"][NAMES[seq - 1]]
            assert (p["event_kind"], p["execution_id"], p["qty_delta"], p["price"], p["fee"]) == (
                "FILL", part["execution_id"], part["quantity_delta"], part["price"], part["fee"])
            match = cut.records[cb.position - 1]["content"]
            assert match["binding"] == asdict(ticket) and match["order"] == order["order"]
            assert match["economics"] == {k: v for k, v in p.items() if k not in ("report_id", "source_sequence")}
        else:
            assert p["event_kind"] == "STATUS" and "execution_id" not in p
            assert p["status"] == {1: "ACK", 3: "PARTIAL", 5: "FILLED"}[seq]
    assert all(len(set(column)) == 5 for column in zip(*ids, strict=True))
    return cut


def _consume(book, original, actual, ticket, n, seq, expected):
    # P1 and the PARTIAL notification occupy position 8. Pin the whole envelope.
    if (type(actual) is not Callback or type(actual.position) is not int
            or type(actual.raw) is not bytes or actual != original):
        raise ValueError("PARTS_WRONG_CALLBACK")
    event = decode(actual.raw, "ExecutionReport")
    p = event["payload"]
    assert p["source_sequence"] == str(seq)
    before, prefix = book.account(), book.audit()
    assert len(prefix) == n - 1
    if prefix:
        assert before == prefix[-1]["after"]
    result = book.consume(actual.raw, source=SOURCE, callback_id=actual.callback_id)
    after, rows = book.account(), book.audit()
    assert len(rows) == n and q.wire(rows[:-1]) == q.wire(prefix)
    row = rows[-1]
    assert result == row["result"] == expected
    assert type(row["received_sequence"]) is int and row["received_sequence"] == n
    assert row["source_sequence"] == str(seq) and row["action"] == p["event_kind"]
    assert row["event_hash"] == digest(event) and row["event_id"] == event["event_id"]
    assert row["report_id"] == p["report_id"] and row["callback_id"] == actual.callback_id
    assert row["execution_id"] == p.get("execution_id") and row["source"] == SOURCE
    assert row["attempt_id"] == ticket.attempt_id and row["epoch"] == ticket.epoch
    assert row["reservation_id"] == ticket.reservation_id and row["intent_hash"] == ticket.order_hash
    assert row["decision_hash"] == ticket.grant.decision_hash
    assert row["binding_hash"] == rows[0]["binding_hash"]
    assert row["transaction_id"] == digest([row["binding_hash"], n, actual.callback_id,
                                            sha256(actual.raw).hexdigest()])
    assert len({r["transaction_id"] for r in rows}) == n
    assert row["before"] == before and row["after"] == after
    delta = tuple(b - a for a, b in zip(q.economics(before), q.economics(after), strict=True))
    if expected == "BOOKED":
        qty = int(p["qty_delta"])
        cost = qty * Decimal(p["price"]) + Decimal(p["fee"])
        assert delta == (-cost, qty, -cost, 1)
        assert row["batch"] == dict(execution_id=p["execution_id"], shares=qty,
                                    securities_debit=str(cost), cash_credit=str(cost))
    else:
        assert row["batch"] is None and delta == (0, 0, 0, 0) and after == before
    q.emit("PARTS_INSTANCE", ordinal=n, source_sequence=seq, position=actual.position,
           delta=delta, audit=row, consumption_ack="UNKNOWN")
    return after


def _five(source, ticket, cut, book, case, swap):
    retained = q.wire([book.account(), book.audit()])
    for n, (seq, verdict) in enumerate(zip(ORDER[case], RESULTS[case], strict=True), 1):
        # The negative nodes also use the actual gateway, never a changed callback.
        requested = {3: 3, 5: 2}[n] if swap == n else seq
        actual = source.request("replay_part", requested)
        assert source.cut == cut
        assert q.wire([book.account(), book.audit()]) == retained
        original = cut.callbacks[seq - 1]
        if swap == n:
            assert case == "S12" and actual.position == original.position == 8
            with pytest.raises(ValueError) as error:
                _consume(book, original, actual, ticket, n, seq, verdict)
            assert error.value.args == ("PARTS_WRONG_CALLBACK",)
            assert q.wire([book.account(), book.audit()]) == retained and len(book.audit()) == n - 1
            return
        view = _consume(book, original, actual, ticket, n, seq, verdict)
        qty = (4 if case == "S11" else 6) if n <= 2 else 10
        assert q.economics(view) == (1000 - 10 * qty, qty, 100 - 10 * qty, 1 if n <= 2 else 2)
        assert view["status"] == ("PARTIAL" if n <= 2 else "FILLED")
        retained = q.wire([view, book.audit()])
    batches = [r["batch"]["execution_id"] for r in book.audit() if r["batch"] is not None]
    assert sorted(batches) == ["qa-p1", "qa-p2"]


def _terminal(source, cut, revision):
    # Two fill pages share one stream. Preserve both in source order.
    snapshot = source.request("query", revision)
    assert snapshot.watermark == snapshot.manifest["barrier"] == len(cut.records) + 1
    assert source.cut.callbacks == cut.callbacks and source.cut.records[:-1] == cut.records
    assert source.cut.records[-1]["kind"] == "BARRIER"
    streams = {}
    for page in snapshot.pages:
        rows = streams.setdefault(page["stream"], [])
        assert page["index"] == len(rows)
        rows.extend(page["rows"])
    assert len(snapshot.pages) == 8 and len(streams) == 7 and len(streams["fills"]) == 2
    assert streams == q.project_source(cut.records, 10)
    q.emit("parts_terminal", checkpoint=asdict(source.cut.checkpoint), snapshot=asdict(snapshot))
    return streams


def _boundary(db, source, plan, ctx, qa, case, anchor):
    # Pass the full unmodified checkpoint. Never split the order into two E1 runs.
    report = replace(ctx.session, principal="sim1", role="LOCAL_SIM", operation="REPORT")
    assert existing_access(report, "REPORT", SCOPE)
    first = qa["executions"][NAMES[ORDER[case][0] - 1]]["execution_id"]
    t4 = T4(source.origin, plan.binding_hash, report, source.root, source.config, q.SESSIONS.get,
            source.cut.checkpoint, qa["initial_state"]["cash"], first, anchor)
    with pytest.raises(HistoryError) as caught:
        t4.initialize(db)
    assert caught.value.args == ("T4_SOURCE",)
    store._idle(db)
    q.emit(case + "_T4_BLOCKED", execution=first, checkpoint=asdict(t4.checkpoint),
           reason=str(caught.value), callbacks=len(source.cut.callbacks), consumption_ack="UNKNOWN")


def _run(db, ctx, vectors, root, case, *, boundary=False, swap=None):
    data = q.INPUT.read_bytes()
    assert sha256(data).hexdigest() == q.CHECKSUM
    qa = json.loads(data)
    scenario, = (s for s in qa["scenarios"] if s["id"] == case)
    assert scenario["input"] == "I" and scenario["oracle"] == "filled_parts"
    assert scenario["actions"] == ["submit", *(NAMES[i - 1] for i in ORDER[case])]
    assert qa["initial_state"]["cash"] == "1000.00" and qa["initial_state"]["positions"] == {"SYNTH": "0"}
    assert not ctx.portfolio.outstanding
    assert (ctx.portfolio.cash_cents, ctx.portfolio.shares, ctx.portfolio.reserved_cents) == (100000, 0, 0)
    database = recovery._database(db)
    recovery._empty(db, root)
    raw, ctx = q.project(qa, ctx, vectors)
    keys = Keys(*(str(uuid4()) for _ in range(4)))
    q.emit(case, scenario=scenario, fixture=q.CHECKSUM, database=database, keys=asdict(keys))
    plan = q.issue(db, raw, ctx, keys)
    with ExitStack() as stack:
        source, ticket = q.dispatch(db, raw, ctx, plan, stack, root)
        book = q.open_book(db, source, ticket, ctx, raw, plan, qa["initial_state"]["cash"], parts=True)
        assert q.economics(book.account()) == (1000, 0, 100, 0) and not book.audit()
        prior = q.committed(db, ticket)
        anchor, = db.execute("SELECT revision,fingerprint FROM oms_control").fetchall()
        assert anchor[0] == prior.revision
        cut = _originals(source, ticket, qa)
        if boundary:
            _boundary(db, source, plan, ctx, qa, case, anchor)
            assert not book.audit()
        else:
            _five(source, ticket, cut, book, case, swap)
            if swap is None:
                streams = _terminal(source, cut, prior.revision)
        source.finish()
    final = source.read((cut.checkpoint,))
    assert final == source.cut
    with connect(database[3]) as reader:
        assert recovery._database(reader) == database
        local = q.committed(reader, ticket)
        assert local.state["status"] == "OPEN" and "qa03_spend" not in local.facts
        assert local.facts == prior.facts and local.state == prior.state and local.state["reserved"] == 10000
        assert reader.execute("SELECT revision,fingerprint FROM oms_control").fetchall() == [anchor]
        recovery._no_dispatch(reader, root / "consumption")
    if not boundary and swap is None:
        oracle = qa["oracles"]["filled_parts"]
        assert source.counters["C"] == oracle["calls"] == 1
        assert source.counters["S"] == len(streams["outcomes"]) == oracle["submissions"] == 1
        assert book.account()["batch_count"] == oracle["ledger_business_events"] == 2
        assert oracle["releases"] == 0
        assert streams["balances"] == [["USD", oracle["cash"]]]
        assert streams["positions"] == [["SYNTH", int(oracle["position"])]]
        assert book.reconcile(scope=SCOPE, source=SOURCE, cash=dict(streams["balances"]),
                              shares=oracle["position"], reserved_usd=oracle["reserved"])
        q.emit(case + "_INSTANCE_ONLY", counters=source.counters, account=book.account(),
               oms_reserved_cents=local.state["reserved"], durable_batches="UNKNOWN",
               consumption_ack="UNKNOWN")


@pytest.mark.parametrize("case", ["S11", "S12"])
def test_parts_five_deliveries(db, ctx, vectors, tmp_path, case):
    _run(db, ctx, vectors, tmp_path / case, case)


@pytest.mark.parametrize("case", ["S11", "S12"])
def test_parts_t4_boundary(db, ctx, vectors, tmp_path, case):
    _run(db, ctx, vectors, tmp_path / case, case, boundary=True)


@pytest.mark.parametrize("ordinal", [3, 5])
def test_s12_same_position_swap(db, ctx, vectors, tmp_path, ordinal):
    _run(db, ctx, vectors, tmp_path / "S12", "S12", swap=ordinal)
