"""Shared observations for the two independent QA-03 intent-entry nodes."""

import json
from contextlib import ExitStack
from dataclasses import asdict, replace
from decimal import Decimal
from hashlib import sha256
from uuid import uuid4

from backend.core.contracts import SCOPE, SOURCE
from backend.data import outbox
from backend.oms import store
from backend.risk.dispatch import existing_access
from backend.risk.gate import plan_t1
from backend.risk.model import Exposure, Intake, Keys
from tests.acceptance.simulator import qa03_v1 as q
from tests.oms.conftest import connect


def initial(db, ctx, vectors, case, actions):
    data = q.INPUT.read_bytes()
    assert sha256(data).hexdigest() == q.CHECKSUM
    qa = json.loads(data)
    scenario, = (s for s in qa["scenarios"] if s["id"] == case)
    assert scenario["actions"] == actions and scenario["oracle"] == "filled_once"
    assert scenario["input"] == qa["executions"]["E1"]["order_alias"] == "I"
    opening = qa["initial_state"]
    assert opening["cash"] == "1000.00" and opening["positions"] == {"SYNTH": "0"}
    assert ctx.portfolio.cash_cents == 100000 and not ctx.portfolio.outstanding
    assert ctx.portfolio.shares == ctx.portfolio.reserved_cents == 0
    with db.transaction():
        tx = store.committed(db)
        assert tx.revision == 0 and tx.state["status"] == "EMPTY" and not tx.facts
        assert tx.state["reserved"] == 0 and not tx.state["frozen"]
        assert db.execute("SELECT * FROM data01.intake").fetchall() == []
        assert db.execute("SELECT * FROM data01.delivery").fetchall() == []
    raw, ctx = q.project(qa, ctx, vectors)
    keys = Keys(*(str(uuid4()) for _ in range(4)))
    q.emit(case, fixture=q.CHECKSUM, scenario=scenario, initial=opening, session=asdict(ctx.session),
           intent=raw.decode(), authorization=keys.authorization_id)
    return qa, raw, ctx, keys


def propose_locked(tx, raw, ctx, keys):
    """Pass the two actual account-locked reads to RISK. Retain their row versions."""
    order = outbox.canonical_intent(json.loads(raw))

    def read(column):
        return tx.db.execute(f"""
            SELECT xmin::text, intent FROM data01.intake
            WHERE environment=%s AND account_id=%s AND {column}=%s
        """, (*SCOPE, order[column])).fetchall()

    by_key = read("idempotency_key")
    by_id = read("intent_id")
    assert by_key == by_id and len(by_id) <= 1
    seen = Intake(SCOPE, tuple(q.wire(row[1]) for row in by_key),
                  tuple(q.wire(row[1]) for row in by_id), True)
    if by_id:
        assert seen.by_key == seen.by_id == (tx.get("originals")["intent"].encode(),)
        reserve = tx.get("reserve")
        assert tuple(reserve["scope"]) == SCOPE
        assert reserve["reserved_cents"] == tx.state["reserved"] == 10000
        hold = Exposure(**dict(reserve, scope=SCOPE))
        if tx.state["status"] == "OPEN":
            hold = replace(hold, state="OPEN")
        ctx = replace(ctx, portfolio=replace(ctx.portfolio, reserved_cents=hold.reserved_cents,
                                             outstanding=(hold,)))
    plan = plan_t1(raw, ctx, seen, keys)
    pid, xid = tx.db.execute("SELECT pg_backend_pid(), pg_current_xact_id()::text").fetchone()
    q.emit("locked_request", raw=raw.decode(), key=order["idempotency_key"], ref=order["intent_id"],
           backend=pid, xid=xid, by_key=by_key, by_id=by_id, verdict=asdict(plan.verdict))
    if by_id:
        assert plan.decision is plan.issuance is plan.reservation is plan.binding_hash is None
    return plan, by_id[0][0] if by_id else None, pid, int(xid)


def fill_once(db, root, qa, raw, ctx, plan, *, conflict=None):
    """Use the original gateway, T4 writer process and retained-cursor readback."""
    from backend.oms.qa03 import observe

    schema, = db.execute("SELECT current_schema()").fetchone()
    with ExitStack() as stack:
        source, ticket = q.dispatch(db, raw, ctx, plan, stack, root)
        book = q.open_book(db, source, ticket, ctx, raw, plan, qa["initial_state"]["cash"])
        original = q.committed(db, ticket)
        assert q.economics(book.account()) == (1000, 0, 100, 0) and not book.audit()
        if conflict is not None:
            accepted = source.cut
            conflict(db, original)
            assert source.read((accepted.checkpoint,)) == accepted
        current = q.committed(db, ticket)
        assert (current.revision, current.state, current.facts) == (
            original.revision, original.state, original.facts)
        before = q.source_cut(source, ticket, current.revision)
        assert not before["fills"] and before["orders"][0]["status"] == "OPEN"
        assert before["orders"][0]["leaves"] == 10 and current.state["reserved"] == 10000
        assert current.get("originals") == q.originals(ctx, raw, plan)
        fill, payload, t4, view = q.deliver(db, source, ticket, book, ctx, plan, qa, 1,
                                           current, None, None, schema)
        live = q.source_cut(source, ticket, q.committed(db, ticket).revision)
        source.finish()

    recovered = source.read((source.cut.checkpoint,))
    assert recovered == source.cut and recovered.checkpoint.revision == 5
    assert recovered.callbacks[1] == fill and payload["execution_id"] == qa["executions"]["E1"]["execution_id"]
    streams = q.filled_streams(recovered)
    assert streams == live
    outcome, = (row for row in recovered.records if row["kind"] == "OUTCOME")
    assert outcome["identity"] == ticket.ref and outcome["content"]["state"] == "ACCEPTED"
    order, = streams["orders"]
    assert order["status"] == "FILLED" and (order["cumulative"], order["leaves"]) == (10, 0)
    with connect(schema) as reader:
        restored = observe(reader, t4, view.cursor, final_checkpoint=recovered.checkpoint)
        assert restored == view and q.economics(restored.account) == (900, 10, 0, 1)
        batches, spent, released = q.counts(reader)
        final = q.committed(reader, ticket)
    oracle = qa["oracles"]["filled_once"]
    assert source.counters["C"] == oracle["calls"] == 1
    assert len(streams["outcomes"]) == oracle["submissions"] == 1
    assert batches == oracle["ledger_business_events"] == 1
    assert spent == 1 and released == oracle["releases"] == 0
    assert final.state == dict(original.state, status="FILLED", reserved=0)
    assert final.facts == dict(original.facts, qa03_spend={payload["execution_id"]: asdict(restored.posting)})
    assert restored.posting.reservation_id == ticket.reservation_id and restored.posting.consumed_cents == 10000
    assert streams["balances"] == [["USD", oracle["cash"]]] and Decimal(oracle["cash"]) == 900
    assert streams["positions"] == [["SYNTH", int(oracle["position"])]] and int(oracle["position"]) == 10
    assert Decimal(oracle["reserved"]) == 0
    session = replace(ctx.session, operation="RECONCILE", principal="oms", role="RECOVERY")
    assert existing_access(session, "RECONCILE", SCOPE)
    assert book.reconcile(scope=SCOPE, source=SOURCE, cash=dict(streams["balances"]),
                          shares=str(order["cumulative"]), reserved_usd=oracle["reserved"])
    q.emit("after_exit", ref=ticket.ref, checkpoint=asdict(recovered.checkpoint), outcome=outcome,
           C=source.counters["C"], S=len(streams["outcomes"]), L=batches, account=restored.account,
           spent=spent, released=released, oms=final.state, cursor=asdict(view.cursor))
