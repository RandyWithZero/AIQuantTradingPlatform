"""Explicit nodes, each in a fresh Ops database. Only the local v1 interfaces.

The source journal and Core book are process-local. Neither their observations
nor these tests' exit codes establish durable S, T4 or external monitoring.
"""

import json
import os
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest

from backend.core.contracts import Acceptance, SCOPE, SOURCE, decode, digest
from backend.core.ledger import Ledger
from backend.data import outbox, quotes
from backend.oms import store
from backend.risk.dispatch import Attempt, Fence, Lease, existing_access, recheck
from backend.risk.gate import plan_t1
from backend.risk.model import Intake, Keys
from backend.simulator import evidence as sim
from backend.simulator.gateway import Gateway
from tests.oms.conftest import connect
from tests.risk.conftest import ctx, vectors  # noqa: F401


INPUT = Path(__file__).with_name("synthetic-inputs.json")
CHECKSUM = "8f83cadc87df459e18762c30d2f66ec742e12aed3cb8db42309e8950f6fc5390"
LEASE = Lease("worker1", 1, "2026-01-05T14:30:30.000Z")
SESSIONS = {
    LEASE.holder: (sim.DOMAIN, frozenset({"submit"}), LEASE.holder),
    "oms": (sim.DOMAIN, frozenset({"read"}), "oms"),
    "venue": (sim.DOMAIN, frozenset({"control"}), "sim1"),
}


def emit(step, **fields):
    print(json.dumps(dict(step=step, **fields), sort_keys=True, default=str), flush=True)


def wire(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def ms(value):
    delta = datetime.fromisoformat(value) - sim.START
    return delta // timedelta(milliseconds=1)


@pytest.fixture
def db():
    if os.getenv("DATA01_OPS_TEST") != "1":
        pytest.fail("Requires an approved isolated Ops data run")
    schema = "qa03_" + uuid4().hex
    with connect(schema) as conn:
        # 001 creates the fixed data01 schema. Never reuse or clear another run.
        conn.execute(Path("db/migrations/001_simulator.up.sql").read_text())
        conn.execute(f"CREATE SCHEMA {schema}")
        store.initialize(conn)
        yield conn


def project(qa, ctx, vectors):
    sample, auth, policy = qa["intent"], qa["authorization"], qa["policy"]
    assert (policy["environment"], policy["allowed_account"]) == SCOPE
    assert policy["live_enabled"] is policy["allow_options"] is False
    assert auth["intent_alias"] == sample["alias"] == "I" and auth["alias"] == "A1"
    assert (auth["environment"], auth["account"]) == (sample["environment"], sample["account"]) == SCOPE
    assert ms(qa["clock_utc"]) == ms(ctx.now) == 0
    assert ms(auth["expires_at"]) == ms(ctx.mandate.expires_at) == 60000
    quote = dict(qa["quote"])
    quote["instrument_id"] = quote.pop("instrument")
    source_time = datetime.fromisoformat(quote["source_time"])
    quote["source_time"] = source_time.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    assert ms(quote["source_time"]) == -1000
    assert quote == json.loads(ctx.evidence)

    # Only use the v1 envelope shapes. No demo business identity or signed event.
    signal, intent = vectors[:2]
    trace, correlation, signal_id, run = (str(uuid4()) for _ in range(4))
    for event in signal, intent:
        event.update(event_id=str(uuid4()), trace_id=trace, correlation_id=correlation)
        event["payload"].update(signal_id=signal_id, strategy_run_id=run,
                                strategy_version=sample["strategy_version"],
                                evidence_snapshot=sample["evidence_snapshot"],
                                instrument_id=sample["instrument"], security_type=sample["security_type"])
    signal["payload"]["target_qty"] = sample["quantity"]
    intent["causation_id"] = signal["event_id"]
    order = intent["payload"]
    order.update(intent_id=str(uuid4()), idempotency_key=sample["idempotency_key"],
                 side=sample["side"], qty=sample["quantity"], limit_price=sample["limit_price"],
                 currency=sample["currency"])
    order.pop("intent_hash")
    order["intent_hash"] = digest(dict(environment=SCOPE[0], account_id=SCOPE[1], payload=order))
    mandate = replace(ctx.mandate, strategy_run_id=run, strategy_version="qa-synthetic-v1")
    return wire(intent), replace(ctx, signal=wire(signal), mandate=mandate)


def propose(db, raw, ctx, keys):
    order = json.loads(raw)["payload"]

    def read(column, key):
        rows = db.execute(f"SELECT intent FROM data01.intake WHERE environment=%s "
                          f"AND account_id=%s AND {column}=%s", (*SCOPE, key))
        return tuple(wire(row[0]) for row in rows)

    seen = Intake(SCOPE, read("idempotency_key", order["idempotency_key"]),
                  read("intent_id", order["intent_id"]), True)
    return plan_t1(raw, ctx, seen, keys)


def originals(ctx, raw, plan):
    return dict(signal=ctx.signal.decode(), intent=raw.decode(), decision=plan.decision.decode(),
                issuance=plan.issuance.decode(), evidence=ctx.evidence.decode(), fixture=CHECKSUM)


def check_writes(db):
    """Compare PostgreSQL insert transactions, independently of logical balances."""
    (intake,), = db.execute("SELECT xmin::text FROM data01.intake").fetchall()
    (delivery,), = db.execute("SELECT xmin::text FROM data01.delivery").fetchall()
    facts = dict(db.execute("SELECT kind, xmin::text FROM oms_fact").fetchall())
    audit = dict(db.execute("SELECT action, xmin::text FROM oms_audit WHERE seq <= 4").fetchall())
    emit("transactions", intake=intake, delivery=delivery, facts=facts, audit=audit)
    assert intake == audit["T1"] == facts["originals"] == facts["binding"] == facts["reserve"]
    assert delivery == audit["RECEIVE"] == facts["work"]
    assert audit["T2"] == facts["attempt"] == facts["attempt_hash"] == facts["consumed_by"]
    assert audit["CALL"] == facts["mapping"]
    assert len({audit[name] for name in ("T1", "RECEIVE", "T2", "CALL")}) == 4


def issue(db, raw, ctx, keys):
    with store.locked(db, "T1") as tx:
        assert tx.revision == 0 and not tx.facts and tx.state["status"] == "EMPTY"
        assert ctx.portfolio.reserved_cents == tx.state["reserved"] == 0
        assert not outbox.pending(db, SCOPE)
        quotes.store(db, SCOPE, ctx.quote)
        quote = quotes.lookup(db, SCOPE, "SYNTH", sim.START)
        assert quote == ctx.quote
        plan = propose(db, raw, replace(ctx, quote=quote), keys)
        assert plan.verdict.passed, plan.verdict
        decision = decode(plan.decision, "RiskDecision")
        grant = json.loads(plan.issuance)
        assert grant["expires_at"] == decision["payload"]["expires_at"] == ctx.mandate.expires_at
        assert grant["authorization_id"] == keys.authorization_id
        assert plan.reservation.reserved_cents == 10000
        assert outbox.record(db, SCOPE, json.loads(raw), decision, grant, ctx.now) == (True, decision)
        tx.add("originals", originals(ctx, raw, plan))
        tx.add("binding", plan.binding_hash)
        tx.add("reserve", asdict(plan.reservation))
        tx.state.update(status="PENDING", reserved=plan.reservation.reserved_cents, lease=asdict(LEASE))
    ref = plan.reservation.intent_id
    assert list(map(str, outbox.pending(db, SCOPE))) == [ref]
    with store.locked(db, "RECEIVE") as tx:
        assert tx.state["status"] == "PENDING" and tx.state["reserved"] == 10000
        assert tx.get("consumed_by") is None
        emit("H2", originals=tx.get("originals"), pending=ref, reserve=tx.get("reserve"),
             binding=tx.get("binding"), session=asdict(ctx.session))
        assert outbox.receive(db, SCOPE, ref) == (json.loads(raw), decision, grant)
        tx.add("work", [ref, ref, keys.authorization_id, keys.reservation_id])
        tx.state["status"] = "READY"
    return plan


def verify_work(tx, ctx, raw, plan):
    """Compare independently committed DATA and OMS records under the account lock."""
    ref = plan.reservation.intent_id
    grant = json.loads(plan.issuance)
    assert tx.get("originals") == originals(ctx, raw, plan)
    assert tx.get("binding") == plan.binding_hash
    assert wire(tx.get("reserve")) == wire(asdict(plan.reservation))
    assert tx.state["reserved"] == 10000 and tx.state["frozen"] is False
    assert not outbox.pending(tx.db, SCOPE)
    work = tx.db.execute("""
        SELECT intent_id::text, client_order_ref::text, authorization_id::text, reservation_id::text
        FROM data01.outbox WHERE environment=%s AND account_id=%s
    """, SCOPE).fetchall()
    assert work == [tuple(tx.get("work"))] == [
        (ref, ref, grant["authorization_id"], grant["reservation_id"])]
    inbox = tx.db.execute("""
        SELECT intent_id::text, authorization_id::text, intent, decision, issuance, issuance_hash
        FROM data01.inbox WHERE environment=%s AND account_id=%s
    """, SCOPE).fetchall()
    assert inbox == [(ref, grant["authorization_id"], json.loads(raw), json.loads(plan.decision),
                      grant, digest(grant))]
    return work[0]


def check(tx, stage, ctx, raw, plan, presented):
    work = verify_work(tx, ctx, raw, plan)
    expected = {"originals", "reserve", "binding", "work"}
    prior = None
    if stage != "T2":
        expected.update(("attempt", "attempt_hash", "consumed_by"))
        claimed = tx.get("attempt")
        prior = Attempt(**dict(claimed, lease=Lease(**claimed["lease"])))
    # This fresh lab has no prior order, alias, dispute, release or receipt.
    assert set(tx.facts) == expected and all(list(rows) == ["one"] for rows in tx.facts.values())
    fence = Fence(SCOPE, "RISK", tx.get("binding"), work, Lease(**tx.state["lease"]),
                  True, True, True, tx.state["status"], prior, tx.get("attempt_hash"),
                  tx.get("consumed_by"), prior is None)
    principal, role = ("sim1", "LOCAL_SIM") if stage == "H3" else (LEASE.holder, "EXECUTOR")
    session = replace(ctx.session, operation=stage, principal=principal, role=role)
    portfolio = replace(ctx.portfolio, reserved_cents=tx.state["reserved"],
                        outstanding=(replace(plan.reservation, state=tx.state["status"]),))
    quote = quotes.lookup(tx.db, SCOPE, "SYNTH", sim.START)
    current = replace(ctx, session=session, portfolio=portfolio, quote=quote)
    verdict = recheck(stage, raw, current, plan, fence, presented)
    emit(stage, session=asdict(session), fence=asdict(fence), verdict=asdict(verdict),
         portfolio=asdict(portfolio), quote=asdict(quote))
    assert verdict.passed, verdict
    return current, fence, verdict


def dispatch(db, raw, ctx, plan):
    with store.locked(db, "T2") as tx:
        check(tx, "T2", ctx, raw, plan, LEASE)
        attempt = Attempt(str(uuid4()), tx.get("binding"), LEASE, ctx.now)
        tx.add("attempt", asdict(attempt))
        tx.add("attempt_hash", digest(asdict(attempt)))
        tx.add("consumed_by", attempt.attempt_id)
        tx.state["status"] = "ATTEMPTED"

    with store.locked(db, "CALL") as tx:
        current, fence, verdict = check(tx, "CALL", ctx, raw, plan, attempt)
        original = tx.get("originals")
        order = json.loads(original["intent"])["payload"]
        risk = json.loads(original["decision"])["payload"]
        issuance = json.loads(original["issuance"])
        grant = sim.Grant("synthetic-risk", issuance["decision_event_id"], issuance["decision_hash"],
                          issuance["authorization_id"], ms(issuance["valid_from"]),
                          ms(issuance["expires_at"]), issuance["risk_version"])
        lease = fence.lease
        ticket = sim.Attempt(sim.DOMAIN, order["intent_id"], order["idempotency_key"],
                             order["intent_hash"], risk["decision_id"], issuance["reservation_id"],
                             grant, fence.attempt.attempt_id, lease.holder, lease.epoch, ms(lease.expires_at))
        origin = sim.Origin(ctx.signal, raw, plan.decision, ticket, digest(asdict(grant)),
                            digest(asdict(ticket)), sim.GENERATION)
        local = sim.Local(sim.GENERATION, (ticket,), fence.consumed_by, grant, fence.work[3],
                          risk["reserved_amount"], (), (fence.work[1],), (), (), fence.history_verified)
        assert current.quote.as_of == sim.START
        review = sim.Review(ms(current.now), lease.holder, lease.epoch, ticket.lease_end,
                            current.risk_version, current.mandate.policy_hash, origin.attempt_digest,
                            0, ms(current.portfolio.as_of), current.clock_skew_ms, current.connected,
                            current.healthy, current.entitled, current.quote.delayed, current.revoked,
                            current.kill_switch, current.frozen, tx.state["since"], verdict.passed)
        config = sim.Config(*SCOPE, "synthetic", "in_process", False, False,
                            "SYNTH", "LOCAL_SIM", "USD", 1)
        gateway = Gateway(config, origin, local, review, SESSIONS.get)
        gateway.preflight(lease.holder, ticket)
        check(tx, "H3", ctx, raw, plan, attempt)
        assert gateway.counters("oms") == dict(C=0, S=0, calls=())
        assert gateway.lookup("oms", ticket.ref) is None
        emit("before_submit", ticket=asdict(ticket), config=asdict(config), review=asdict(review))
        accepted = gateway.submit(lease.holder, ticket)
        assert accepted.state == "ACCEPTED" and accepted.ref == ticket.ref
        assert gateway.lookup("oms", ticket.ref) == accepted
        ack = gateway.verify_callback("oms", ticket.ref, accepted.response)
        assert ack["payload"]["status"] == "ACK"
        tx.add("mapping", dict(ref=accepted.ref, order=accepted.order_id, position=accepted.position,
                               ack=accepted.response.raw.decode(), callback=accepted.response.callback_id))
        tx.state["status"] = "OPEN"
    return gateway, ticket


def source_cut(gateway, ticket, revision):
    ref = ticket.ref
    counters = gateway.counters("oms")
    cut = gateway.query("oms", ref, revision)
    emit("instance_only", counters=counters, snapshot=asdict(cut))
    assert counters == dict(C=1, S=1, calls=("ACCEPTED",))
    assert gateway.complete("oms", ref, cut, revision)
    assert cut.watermark == cut.manifest["barrier"] == len(cut.records)
    assert gateway.reread("oms", ref, cut.watermark) == cut
    streams = {page["stream"]: page["rows"] for page in cut.pages}
    assert len(streams) == len(cut.pages) == 7
    assert streams["corrections"] == [] and streams["unsettled"] == [["USD", "0.00"]]
    outcome, = streams["outcomes"]
    order, = streams["orders"]
    assert outcome["state"] == "ACCEPTED" and outcome["binding"] == asdict(ticket)
    assert order["ref"] == ref and order["order"] == "O1"
    return streams


def open_book(db, gateway, ticket, ctx, raw, plan, opening):
    """Translate only verified source and committed local facts into Core's input."""
    with store.locked(db, "READ_MAPPING") as tx:
        work = verify_work(tx, ctx, raw, plan)
        assert tx.state["status"] == "OPEN"
        streams = source_cut(gateway, ticket, tx.revision)
        assert streams["fills"] == [] and streams["orders"][0]["status"] == "OPEN"
        assert streams["positions"] == [["SYNTH", 0]] and streams["balances"] == [["USD", opening]]
        original = gateway.lookup("oms", ticket.ref)
        assert original.state == "ACCEPTED" and original.position == streams["outcomes"][0]["position"]
        mapping = tx.get("mapping")
        assert mapping == dict(ref=original.ref, order=original.order_id, position=original.position,
                               ack=original.response.raw.decode(), callback=original.response.callback_id)
        assert mapping["order"] == streams["orders"][0]["order"]
        assert mapping["ref"] == work[1] == ticket.ref
        attempt = tx.get("attempt")
        assert digest(attempt) == tx.get("attempt_hash")
        assert attempt["attempt_id"] == tx.get("consumed_by") == ticket.attempt_id
        assert attempt["lease"]["epoch"] == ticket.epoch
        grant = json.loads(tx.get("originals")["issuance"])
        risk = json.loads(tx.get("originals")["decision"])["payload"]
        verified = Acceptance(SCOPE, SOURCE, attempt["attempt_id"], tx.get("consumed_by"),
                              attempt["lease"]["epoch"], mapping["ref"], risk["intent_hash"],
                              grant["decision_hash"], work[2], work[3], risk["reserved_amount"])
        emit("mapped", mapping=mapping, binding=asdict(verified))
    return Ledger(intent=raw, decision=plan.decision, accepted=verified, cash={"USD": opening},
                  live_enabled=False, allow_options=False)


def economics(view):
    assert view["hold"] is None
    return (Decimal(view["cash"]["USD"]), int(view["position"]["qty"]),
            Decimal(view["reserved_usd"]), view["batch_count"])


def replay_intent(db, ctx, raw, keys, plan):
    with store.locked(db, "REPLAY") as tx:
        verify_work(tx, ctx, raw, plan)
        assert tx.state["status"] == "OPEN"
        current = replace(ctx, portfolio=replace(ctx.portfolio, reserved_cents=tx.state["reserved"],
                                                 outstanding=(replace(plan.reservation, state="OPEN"),)))
        replay = propose(db, raw, current, keys)
        assert replay.verdict.reasons == ("REPLAY",) and replay.replay_id == plan.reservation.intent_id
        assert replay.decision is replay.issuance is replay.reservation is None
        assert outbox.replay(db, SCOPE, json.loads(raw)) == json.loads(plan.decision)
        tx.outcome(replay.verdict.primary)
        emit("replay", result=asdict(replay), mapping=tx.get("mapping"), owner=tx.get("consumed_by"))


def committed(db, ticket):
    with db.transaction():
        tx = store.committed(db)
        assert tx.get("consumed_by") == tx.get("attempt")["attempt_id"] == ticket.attempt_id
        assert tx.get("work")[2] == ticket.grant.authorization_id
        assert tx.get("mapping")["ref"] == ticket.ref
        assert "release" not in tx.facts
        check_writes(db)
        return tx


def deliver(db, gateway, ticket, book, ctx, plan, qa, count):
    ref = ticket.ref
    e1 = qa["executions"]["E1"]
    report = replace(ctx.session, principal="sim1", role="LOCAL_SIM", operation="REPORT")
    assert existing_access(report, "REPORT", SCOPE)
    qty = int(e1["quantity_delta"])
    fill = gateway.match("venue", ref, e1["execution_id"], qty, e1["price"])
    event = gateway.verify_callback("oms", ref, fill)
    p = event["payload"]
    decision = json.loads(plan.decision)
    assert event["causation_id"] == decision["event_id"]
    assert event["trace_id"] == decision["trace_id"] == json.loads(ctx.signal)["trace_id"]
    assert p["intent_id"] == p["client_order_ref"] == ref
    assert p["event_kind"] == "FILL" and p["execution_id"] == e1["execution_id"]
    assert p["source"] == SOURCE and p["currency"] == "USD" and p["qty_unit"] == "SHARE"
    assert (p["qty_delta"], p["price"], p["fee"]) == (str(qty), e1["price"], e1["fee"])
    assert p["fee"] == "0.00"
    cost = qty * Decimal(e1["price"]) + Decimal(e1["fee"])
    assert cost == Decimal("100.00")
    for n in range(count):
        callback = fill
        if n:
            callback, = gateway.replay("oms", ref, (int(p["source_sequence"]),))
        assert callback == fill and gateway.verify_callback("oms", ref, callback) == event
        before = book.account()
        emit("E1", ordinal=n + 1, callback=callback.callback_id, raw=callback.raw.decode(),
             position=callback.position, session=asdict(report))
        result = book.consume(callback.raw, source=SOURCE, callback_id=callback.callback_id)
        after = book.account()
        rows = book.audit()
        receipt = rows[-1]
        local = committed(db, ticket)
        emit("receipt", receipt=receipt, counters=gateway.counters("oms"),
             owner=local.get("consumed_by"), oms_reserved_cents=local.state["reserved"])
        assert result == receipt["result"] == ("DUPLICATE" if n else "BOOKED")
        assert len(rows) == receipt["received_sequence"] == n + 1
        assert receipt["before"] == before and receipt["after"] == after
        assert receipt["callback_id"] == fill.callback_id and receipt["event_hash"] == digest(event)
        assert receipt["event_id"] == event["event_id"] and receipt["report_id"] == p["report_id"]
        assert receipt["attempt_id"] == ticket.attempt_id and receipt["execution_id"] == p["execution_id"]
        assert receipt["reservation_id"] == ticket.reservation_id
        assert receipt["batch"] == (None if n else dict(execution_id=p["execution_id"], shares=qty,
                                                        securities_debit=str(cost), cash_credit=str(cost)))
        delta = tuple(a - b for a, b in zip(economics(after), economics(before), strict=True))
        consumed = Decimal(0) if n else qty * Decimal(qa["intent"]["limit_price"])
        assert delta == ((0, 0, 0, 0) if n else (-cost, qty, -consumed, 1))
        assert -delta[2] - consumed == 0
        emit("difference", cash_usd=delta[0], shares=delta[1], reserved_usd=delta[2],
             batches=delta[3], consumed_usd=consumed, other_decrease_usd=-delta[2] - consumed)
        assert economics(after) == (900, 10, 0, 1)
        assert gateway.counters("oms") == dict(C=1, S=1, calls=("ACCEPTED",))
    return fill, p


def run_case(case, count, db, ctx, vectors):
    data = INPUT.read_bytes()
    assert sha256(data).hexdigest() == CHECKSUM
    qa = json.loads(data)
    scenario, = (s for s in qa["scenarios"] if s["id"] == case)
    assert scenario["actions"] == ["submit"] + ["replay_same_intent"] * (count - 1) + ["E1"] * count
    assert scenario["input"] == qa["executions"]["E1"]["order_alias"] == "I"
    assert scenario["oracle"] == "filled_once"
    initial = qa["initial_state"]
    assert Decimal(initial["cash"]) == Decimal(ctx.portfolio.cash_cents) / 100 == 1000
    assert int(initial["positions"]["SYNTH"]) == ctx.portfolio.shares == 0
    raw, ctx = project(qa, ctx, vectors)
    keys = Keys(*(str(uuid4()) for _ in range(4)))
    emit(case, fixture=CHECKSUM, initial=initial, scenario=scenario, aliases={"I": json.loads(raw)["payload"],
         "A1": keys.authorization_id}, policy=qa["policy"], mandate=asdict(ctx.mandate))
    plan = issue(db, raw, ctx, keys)
    gateway, ticket = dispatch(db, raw, ctx, plan)
    book = open_book(db, gateway, ticket, ctx, raw, plan, initial["cash"])
    baseline = committed(db, ticket)
    for n in range(count):
        if n:
            replay_intent(db, ctx, raw, keys, plan)
        current = committed(db, ticket)
        assert current.facts == baseline.facts and current.state == baseline.state
        assert current.revision == baseline.revision + n
        assert economics(book.account()) == (1000, 0, 100, 0) and not book.audit()
        cut = source_cut(gateway, ticket, current.revision)
        assert not cut["fills"] and cut["orders"][0]["status"] == "OPEN"
        assert cut["positions"] == [["SYNTH", 0]] and cut["balances"] == [["USD", initial["cash"]]]
        emit("I", ordinal=n + 1, owner=current.get("consumed_by"), account=book.account())

    fill, payload = deliver(db, gateway, ticket, book, ctx, plan, qa, count)
    final = committed(db, ticket)
    streams = source_cut(gateway, ticket, final.revision)
    match, = streams["fills"]
    order, = streams["orders"]
    assert match["order"] == order["order"] and match["position"] == fill.position
    assert match["binding"] == asdict(ticket)
    assert match["economics"] == {k: v for k, v in payload.items() if k not in ("report_id", "source_sequence")}
    assert order["status"] == "FILLED" and order["leaves"] == 0 and order["cumulative"] == 10
    oracle = qa["oracles"][scenario["oracle"]]
    assert streams["balances"] == [["USD", oracle["cash"]]]
    assert streams["positions"] == [["SYNTH", int(oracle["position"])]]
    assert sum(row["batch"] is not None for row in book.audit()) == oracle["ledger_business_events"]
    session = replace(ctx.session, operation="RECONCILE", principal="oms", role="RECOVERY")
    assert existing_access(session, "RECONCILE", SCOPE)
    remaining = order["leaves"] * Decimal(json.loads(raw)["payload"]["limit_price"])
    assert remaining == Decimal(oracle["reserved"])
    assert book.reconcile(scope=SCOPE, source=SOURCE, cash=dict(streams["balances"]),
                          shares=str(streams["positions"][0][1]), reserved_usd=f"{remaining:.2f}")
    # No test-side T4 write. Core's computed zero cannot retire the OMS hold.
    emit("local_only", core=book.account(), oms=final.state, durable_source="UNKNOWN",
         release_count="UNKNOWN", audit=db.execute("SELECT * FROM oms_audit ORDER BY seq").fetchall())


def test_s01_local_chain(db, ctx, vectors):
    run_case("S01", 1, db, ctx, vectors)


def test_s02_local_replays(db, ctx, vectors):
    run_case("S02", 3, db, ctx, vectors)
