"""Explicit nodes, each in a fresh Ops database. Only the local v1 interfaces.

The gateway owns the source directory in a separate process. The parent keeps
the original T2 binding and reads the joint Core and OMS commit from storage.
"""

import json
import os
import sqlite3
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from multiprocessing import get_context
from pathlib import Path
from uuid import uuid4

import pytest

from backend.core.contracts import Acceptance, SCOPE, SOURCE, decode, digest
from backend.core.ledger import Ledger
from backend.data import outbox, quotes
from backend.oms import store
from backend.risk.dispatch import Attempt, Fence, Lease, existing_access, recheck
from backend.risk.gate import plan_t1
from backend.risk.model import Intake, Keys, Plan, Verdict
from backend.simulator import evidence as sim
from backend.simulator.gateway import Gateway
from backend.simulator.proof import project as project_source
from tests.oms.conftest import connect
from tests.risk.conftest import ctx, vectors  # noqa: F401


INPUT = Path(__file__).with_name("synthetic-inputs.json")
CHECKSUM = "8f83cadc87df459e18762c30d2f66ec742e12aed3cb8db42309e8950f6fc5390"
LEASE = Lease("worker1", 1, "2026-01-05T14:30:30.000Z")
SUCCESSOR = Lease("worker2", 2, "2026-01-05T14:31:00.000Z")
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
    if not __debug__ or os.getenv("DATA01_OPS_TEST") != "1":
        pytest.fail("Requires an approved isolated Ops data run")
    # Only these database nodes depend on the persistent gateway. Fail before T1.
    from backend.simulator import source
    from backend.oms import qa03
    assert callable(source.read_committed) and callable(qa03.settle)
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


def read_intake(db, raw):
    order = json.loads(raw)["payload"]

    def read(column, key):
        rows = db.execute(f"SELECT intent FROM data01.intake WHERE environment=%s "
                          f"AND account_id=%s AND {column}=%s", (*SCOPE, key))
        return tuple(wire(row[0]) for row in rows)

    return Intake(SCOPE, read("idempotency_key", order["idempotency_key"]),
                  read("intent_id", order["intent_id"]), True)


def admit_intent(db, raw):
    outbox.require_transaction(db)
    seen = read_intake(db, raw)
    if not seen.by_key and not seen.by_id:
        store.committed(db).require_new_intent()
    return seen


def propose(db, raw, ctx, keys):
    return plan_t1(raw, ctx, admit_intent(db, raw), keys)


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


def _entry_quote(db, ctx):
    """Only lookup may supply an eligible quote. Keep rejected input for diagnosis."""
    try:
        return quotes.lookup(db, SCOPE, "SYNTH", sim.START), None
    except ValueError as lookup_error:
        # A future tick is invisible at the cutoff. Require the exact raw sample
        # and its own screen failure before letting risk diagnose either case.
        from tests.acceptance.simulator.qa03_s15 import _sample

        _, sample = _sample(db, ctx, "H0_REJECTED_QUOTE")
        try:
            quotes.screen(sample, sim.START)
        except ValueError as screen_error:
            if (lookup_error.args, screen_error.args) in (
                    (("SNAPSHOT_MISSING",), ("QUOTE_FUTURE",)),
                    (("QUOTE_DELAYED",), ("QUOTE_DELAYED",))):
                return sample, screen_error.args[0]
        raise


def commit_intent(db, raw, ctx, keys, *, locked_check=None):
    with store.locked(db, "T1") as tx:
        if locked_check is not None:
            locked_check(tx)
        seen = admit_intent(db, raw)
        assert tx.revision == 0 and not tx.facts and tx.state["status"] == "EMPTY"
        assert ctx.portfolio.reserved_cents == tx.state["reserved"] == 0
        assert not outbox.pending(db, SCOPE)
        quotes.store(db, SCOPE, ctx.quote)
        quote, rejected = _entry_quote(db, ctx)
        assert quote == ctx.quote
        plan = plan_t1(raw, replace(ctx, quote=quote), seen, keys)
        if plan.verdict.primary in ("ACCOUNT_MISMATCH", "ENVIRONMENT_MISMATCH", "AUTH_SCOPE_MISMATCH"):
            # H0 scope refusals have no RiskDecision. Commit only the quote and
            # the locked T1 audit, never an intake, authorization or reservation.
            assert plan.decision is plan.issuance is plan.reservation is None
            assert plan.binding_hash is plan.replay_id is None
            tx.outcome(plan.verdict.primary)
            return plan
        if rejected is not None and plan.verdict.reasons != (rejected,):
            raise ValueError("REJECTED_QUOTE_VERDICT_MISMATCH")
        if plan.verdict.primary in ("VERSION_UNSUPPORTED", "CURRENCY_MISMATCH", "SCHEMA_INVALID",
                                    "UNIT_INVALID", "FORBIDDEN"):
            # S26 contract and ACL refusals carry one reason and no decision or grant.
            assert plan == Plan(Verdict((plan.verdict.primary,)))
            tx.outcome(plan.verdict.primary)
            return plan
        if plan.verdict.primary in ("QUOTE_DELAYED", "QUOTE_FUTURE", "POSITIONS_STALE", "ENTITLEMENT_MISSING"):
            assert plan.decision is not None and plan.issuance is plan.reservation is None
            assert plan.binding_hash is plan.replay_id is None
            tx.outcome(plan.verdict.primary)
            return plan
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
    return plan


def receive_work(tx, raw, ctx, keys, plan):
    ref = plan.reservation.intent_id
    assert tx.state["status"] == "PENDING" and tx.state["reserved"] == 10000
    assert tx.get("consumed_by") is None
    emit("H2", originals=tx.get("originals"), pending=ref, reserve=tx.get("reserve"),
         binding=tx.get("binding"), session=asdict(ctx.session))
    result = outbox.receive(tx.db, SCOPE, ref)
    assert result == (json.loads(raw), json.loads(plan.decision), json.loads(plan.issuance))
    tx.add("work", [ref, ref, keys.authorization_id, keys.reservation_id])
    tx.state["status"] = "READY"
    return result


def issue(db, raw, ctx, keys, *, locked_check=None):
    if json.loads(raw).get("security_type") == "OPTION":
        # O has no stock payload or two-key lookup. Lock the same account for
        # admission without flushing a successful stock T1 audit on rejection.
        store._idle(db)
        with db.transaction():
            lock = """SELECT pg_backend_pid(),pg_current_xact_id()::text,xmin::text,revision,fingerprint
                      FROM oms_control WHERE environment=%s AND account_id=%s FOR UPDATE"""
            account = db.execute(lock, SCOPE).fetchone()
            if not account:
                raise RuntimeError("ACCOUNT_UNAVAILABLE")
            tx = store.committed(db)
            if locked_check is not None:
                locked_check(tx)
            tx.require_new_intent()
            rows = tuple(db.execute("SELECT 1 FROM data01.intake LIMIT 1").fetchall())
            assert not rows and not tx.facts and tx.revision == 0 and tx.state["status"] == "EMPTY"
            assert tx.state["reserved"] == ctx.portfolio.reserved_cents == 0
            plan = plan_t1(raw, ctx, Intake(SCOPE, rows, rows, True), keys)
            assert plan.verdict.passed is False and plan.decision is plan.issuance is None
            assert plan.binding_hash is plan.reservation is plan.replay_id is None
            assert db.execute(lock, SCOPE).fetchone() == account
        return plan

    plan = commit_intent(db, raw, ctx, keys, locked_check=locked_check)
    if not plan.verdict.passed:
        return plan
    ref = plan.reservation.intent_id
    assert list(map(str, outbox.pending(db, SCOPE))) == [ref]
    with store.locked(db, "RECEIVE") as tx:
        receive_work(tx, raw, ctx, keys, plan)
    return plan


def verify_work(tx, ctx, raw, plan, *, frozen=False):
    """Compare independently committed DATA and OMS records under the account lock."""
    ref = plan.reservation.intent_id
    grant = json.loads(plan.issuance)
    assert tx.get("originals") == originals(ctx, raw, plan)
    assert tx.get("binding") == plan.binding_hash
    assert wire(tx.get("reserve")) == wire(asdict(plan.reservation))
    assert tx.state["reserved"] == 10000 and tx.state["frozen"] is frozen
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


class ClaimDenied(AssertionError):
    """Carry the actual locked T2 refusal out of the rolled-back transaction."""

    def __init__(self, verdict, current, fence):
        super().__init__(verdict)
        self.verdict, self.current, self.fence = verdict, current, fence


def check(tx, stage, ctx, raw, plan, presented, *, worker=LEASE):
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
    principal, role = ("sim1", "LOCAL_SIM") if stage == "H3" else (worker.holder, "EXECUTOR")
    session = replace(ctx.session, operation=stage, principal=principal, role=role)
    portfolio = replace(ctx.portfolio, reserved_cents=tx.state["reserved"],
                        outstanding=(replace(plan.reservation, state=tx.state["status"]),))
    quote = quotes.lookup(tx.db, SCOPE, "SYNTH", datetime.fromisoformat(ctx.now))
    assert quote == ctx.quote
    current = replace(ctx, session=session, portfolio=portfolio, quote=quote)
    verdict = recheck(stage, raw, current, plan, fence, presented)
    emit(stage, session=asdict(session), fence=asdict(fence), verdict=asdict(verdict),
         portfolio=asdict(portfolio), quote=asdict(quote))
    if stage == "T2" and not verdict.passed:
        raise ClaimDenied(verdict, current, fence)
    assert verdict.passed, verdict
    return current, fence, verdict


def write_source(pipe, root, config, origin, local, review, worker=LEASE):
    """Single writer. Only an explicit request from the parent advances it."""
    with pipe:
        ticket = origin.attempt
        ref = ticket.ref
        # Bind the submit session to the executor retained before T2, never to
        # an owner inferred from the incoming ticket or the latest control row.
        assert worker in (LEASE, SUCCESSOR)
        assert (ticket.owner, ticket.epoch, ticket.lease_end) == (
            worker.holder, worker.epoch, ms(worker.expires_at))
        sessions = SESSIONS.copy()
        del sessions[LEASE.holder]
        sessions[worker.holder] = (sim.DOMAIN, frozenset({"submit"}), worker.holder)
        gateway = Gateway(config, origin, local, review, sessions.get, source_dir=root)
        gateway.preflight(worker.holder, ticket)
        assert gateway.lookup("oms", ref) is None
        pipe.send(gateway.counters("oms"))
        accepted = fill = None
        parts = 0
        while True:
            try:
                action, arg = pipe.recv()
            except EOFError:
                return
            if action == "submit" and accepted is None:
                accepted = gateway.submit(worker.holder, ticket)
                callbacks = (accepted.response,)
                result = accepted
            elif action == "query" and accepted is not None:
                result = gateway.query("oms", ref, arg)
                assert gateway.complete("oms", ref, result, arg)
                assert gateway.reread("oms", ref, result.watermark) == result
            elif action == "match_part" and accepted is not None and fill is None and parts < 2:
                result = gateway.match("venue", ref, *arg)
                parts += 1
                callbacks = gateway.replay("oms", ref)
                assert len(callbacks) == 1 + 2 * parts and result == callbacks[-2]
            elif action == "replay_part" and parts == 2:
                result, = gateway.replay("oms", ref, (arg,))
                gateway.verify_callback("oms", ref, result)
            elif action == "match" and accepted is not None and fill is None and not parts:
                fill = gateway.match("venue", ref, *arg)
                done, = gateway.replay("oms", ref, (3,))
                callbacks = (accepted.response, fill, done)
                result = fill
            elif action == "replay" and fill is not None:
                result, = gateway.replay("oms", ref, (arg,))
            elif action == "finish" and (fill is not None or parts == 2):
                pipe.send(gateway.counters("oms"))
                return
            else:
                raise AssertionError("Unexpected source operation")
            assert gateway.lookup("oms", ref) == accepted
            for callback in callbacks:
                gateway.verify_callback("oms", ref, callback)
            pipe.send((result, callbacks, gateway.counters("oms")))


def receive(pipe):
    if not pipe.poll(30):
        raise TimeoutError("SOURCE_UNKNOWN")
    return pipe.recv()


@contextmanager
def writer(root, config, origin, local, review, *, worker=LEASE):
    ctx = get_context("spawn")
    parent, child = ctx.Pipe()
    process = ctx.Process(target=write_source, args=(child, root, config, origin, local, review, worker))
    process.start()
    child.close()
    try:
        with parent:
            assert receive(parent) == dict(C=0, S=0, calls=())
            yield parent
    finally:
        process.join(30)
        if process.is_alive():
            process.terminate()
            process.join()
    assert process.exitcode == 0


def filled_streams(cut):
    """Join the two original callbacks to their distinct source records."""
    ack, trade, done = cut.callbacks
    assert ack == cut.outcome.response
    status = decode(done.raw, "ExecutionReport")["payload"]
    assert status["event_kind"] == "STATUS" and status["status"] == "FILLED"
    streams = project_source(cut.records, 10)
    order, = streams["orders"]
    match, = streams["fills"]
    assert match["order"] == order["order"] and match["position"] == trade.position
    assert order["status"] == "FILLED" and trade.position < done.position == order["status_at"]
    return streams


class Source:
    """Keep the read key and observed prefix outside the gateway process."""

    def __init__(self, root, config, origin, pipe):
        self.root, self.config, self.origin, self.pipe = root, config, origin, pipe
        self.cut = None

    def read(self, retained):
        from backend.simulator.source import read_committed
        return read_committed(self.root, self.config, self.origin, SESSIONS.get, "oms",
                              self.origin.attempt.ref, retained=retained)

    def finish(self):
        # Read the live call count after the last delivery, including a rejection.
        self.pipe.send(("finish", None))
        assert receive(self.pipe) == self.counters == dict(C=1, S=1, calls=("ACCEPTED",))

    def request(self, action, arg=None, *, lose_checkpoint=False):
        prior = self.cut
        assert (prior is None) == (action == "submit")
        try:
            self.pipe.send((action, arg))
            result, callbacks, self.counters = receive(self.pipe)
        except (EOFError, OSError):
            self.pipe.close()
            emit("writer_unavailable", action=action, ref=self.origin.attempt.ref,
                 gateway_calls="UNKNOWN", source_terminal="UNKNOWN")
            raise
        assert self.counters == dict(C=1, S=1, calls=("ACCEPTED",))
        if lose_checkpoint:
            # Only in the negative node, after the gateway returns and before mapping.
            (self.root / "checkpoint.db").rename(self.root / "held.db")
        try:
            current = self.read(() if prior is None else (prior.checkpoint,))
        except Exception:
            self.pipe.close()
            emit("read_failed", action=action, gateway_calls=self.counters["C"],
                 ref=self.origin.attempt.ref, source_terminal="UNKNOWN")
            raise
        if prior is None:
            assert current.checkpoint.revision == 1 and current.outcome == result
            assert current.callbacks == (result.response,)
        else:
            assert current.outcome == prior.outcome
            replay = action in ("replay", "replay_part")
            assert current.checkpoint.revision == prior.checkpoint.revision + int(not replay)
            if replay:
                assert current == prior
        assert current.callbacks == callbacks
        if action == "query":
            assert current.records == tuple(result.records)
        if action in ("match", "replay"):
            filled_streams(current)
            assert current.callbacks[1] == result
        if action == "match_part":
            assert current.callbacks[:-2] == prior.callbacks and current.callbacks[-2] == result
        if action == "replay_part":
            assert len(current.callbacks) == 5 and current.callbacks[arg - 1] == result
        self.cut = current
        return result


class NotReady(ValueError):
    """A state refusal before risk recheck is not proof of a stale fence."""


def claim(db, raw, ctx, plan, *, before_claim=None, worker=LEASE):
    with store.locked(db, "T2") as tx:
        if before_claim is not None:
            before_claim(tx)
        if tx.state["status"] != "READY":
            raise NotReady("NOT_READY")
        check(tx, "T2", ctx, raw, plan, worker, worker=worker)
        attempt = Attempt(str(uuid4()), tx.get("binding"), worker, ctx.now)
        tx.add("attempt", asdict(attempt))
        tx.add("attempt_hash", digest(asdict(attempt)))
        tx.add("consumed_by", attempt.attempt_id)
        tx.state["status"] = "ATTEMPTED"
    return attempt


def submission(tx, ctx, raw, plan, attempt, *, worker=LEASE):
    current, fence, verdict = check(tx, "CALL", ctx, raw, plan, attempt, worker=worker)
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
    # The live book can differ from the signal's evidence and the opening tick.
    quote_at = ms(current.quote.as_of.isoformat())
    assert current.quote.as_of == sim.START + timedelta(milliseconds=quote_at)
    if current.now == sim.timestamp(0):
        assert quote_at == 0
    review = sim.Review(ms(current.now), lease.holder, lease.epoch, ticket.lease_end,
                        current.risk_version, current.mandate.policy_hash, origin.attempt_digest,
                        quote_at, ms(current.portfolio.as_of), current.clock_skew_ms, current.connected,
                        current.healthy, current.entitled, current.quote.delayed, current.revoked,
                        current.kill_switch, current.frozen, tx.state["since"], verdict.passed)
    config = sim.Config(*SCOPE, "synthetic", "in_process", False, False,
                        "SYNTH", "LOCAL_SIM", "USD", 1)
    return config, origin, local, review


def dispatch(db, raw, ctx, plan, stack, root, *, lose_checkpoint=False, before_claim=None,
             after_claim=None, worker=LEASE):
    attempt = claim(db, raw, ctx, plan, before_claim=before_claim, worker=worker)
    if after_claim is not None:
        after_claim(attempt)
    with store.locked(db, "CALL") as tx:
        config, origin, local, review = submission(tx, ctx, raw, plan, attempt, worker=worker)
        ticket = origin.attempt
        pipe = stack.enter_context(writer(root, config, origin, local, review, worker=worker))
        source = Source(root, config, origin, pipe)
        check(tx, "H3", ctx, raw, plan, attempt)
        emit("before_submit", ticket=asdict(ticket), config=asdict(config), review=asdict(review))
        accepted = source.request("submit", lose_checkpoint=lose_checkpoint)
        assert accepted.state == "ACCEPTED" and accepted.ref == ticket.ref
        ack = decode(source.cut.callbacks[0].raw, "ExecutionReport")
        assert ack["payload"]["status"] == "ACK"
        emit("before_mapping", checkpoint=asdict(source.cut.checkpoint), outcome=asdict(source.cut.outcome))
        tx.add("mapping", dict(ref=accepted.ref, order=accepted.order_id, position=accepted.position,
                               ack=accepted.response.raw.decode(), callback=accepted.response.callback_id))
        tx.state["status"] = "OPEN"
    return source, ticket


def source_cut(source, ticket, revision):
    ref = ticket.ref
    cut = source.request("query", revision)
    emit("barrier", counters=source.counters, checkpoint=asdict(source.cut.checkpoint), snapshot=asdict(cut))
    assert cut.watermark == cut.manifest["barrier"] == len(cut.records)
    streams = {page["stream"]: page["rows"] for page in cut.pages}
    assert len(streams) == len(cut.pages) == 7
    assert streams["corrections"] == [] and streams["unsettled"] == [["USD", "0.00"]]
    outcome, = streams["outcomes"]
    order, = streams["orders"]
    assert outcome["state"] == "ACCEPTED" and outcome["binding"] == asdict(ticket)
    assert order["ref"] == ref and order["order"] == "O1"
    return streams


def open_book(db, source, ticket, ctx, raw, plan, opening, *, parts=False):
    """Translate only verified source and committed local facts into Core's input."""
    with store.locked(db, "READ_MAPPING") as tx:
        work = verify_work(tx, ctx, raw, plan)
        assert tx.state["status"] == "OPEN"
        if parts:
            # A query inserts a barrier. Keep the two-match fixture positions
            # by reading the committed mapping prefix without advancing it.
            cut = source.read((source.cut.checkpoint,))
            assert cut == source.cut and cut.checkpoint.revision == 1 and len(cut.records) == 7
            streams = project_source(cut.records, 10)
            outcome, = streams["outcomes"]
            assert outcome["state"] == "ACCEPTED" and outcome["binding"] == asdict(ticket)
            assert streams["orders"][0]["ref"] == ticket.ref
        else:
            streams = source_cut(source, ticket, tx.revision)
        assert streams["fills"] == [] and streams["orders"][0]["status"] == "OPEN"
        assert streams["positions"] == [["SYNTH", 0]] and streams["balances"] == [["USD", opening]]
        original = source.cut.outcome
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


def first_writer(schema, t4, pending):
    from backend.oms.qa03 import settle

    with connect(schema) as db:
        settle(db, replace(t4, resolve=SESSIONS.get), pending)
    # Do not return the receipt, balance or posting to the parent.


def read_after_exit(schema, t4, pending):
    from backend.oms.qa03 import observe

    child = get_context("spawn").Process(target=first_writer,
                                         args=(schema, replace(t4, resolve=None), pending))
    child.start()
    try:
        child.join(30)
        if child.is_alive():
            child.terminate()
            child.join()
        # No settlement result crossed the process boundary. Only the exact
        # successor of the retained intake may establish a committed booking.
        with connect(schema) as reader:
            view = observe(reader, t4, replace(pending, applied=pending.received))
    except Exception:
        emit("commit_unknown", cursor=asdict(pending), result="UNKNOWN")
        raise
    finally:
        if child.is_alive():
            child.terminate()
            child.join()
    assert child.exitcode == 0
    return view


def durable_rows(db):
    """Raw side-effect check only. Damaged history cannot authorize another write."""
    return tuple(db.execute(statement).fetchall() for statement in (
        "SELECT xmin::text,* FROM t4_control",
        "SELECT xmin::text,* FROM t4_inbox ORDER BY n",
        "SELECT xmin::text,* FROM t4_receipt ORDER BY n",
        "SELECT xmin::text,* FROM t4_batch",
        "SELECT xmin::text,* FROM oms_fact ORDER BY kind,identity",
        "SELECT xmin::text,* FROM oms_audit ORDER BY seq",
    ))


def rewrite_original(db, target, prior):
    """Change one row version in a separate committed transaction, keeping its payload."""
    mark = prior.cursor
    if target == "inbox":
        assert (mark.received, mark.applied) == (1, 1)
        assert economics(prior.account) == (900, 10, 0, 1)
        assert prior.receipts[0]["result"] == "BOOKED" and counts(db) == (1, 1, 0)
        (original, stored, *envelope), = db.execute("""
            SELECT xmin::text, intake_xid::text, callback, source_position, raw
            FROM t4_inbox WHERE n=1
        """).fetchall()
        xid, = mark.intake_xids
        assert (original, stored) == (str(xid & 0xffffffff), str(xid))
        with db.transaction():
            (changed, *after), = db.execute("""
                UPDATE t4_inbox SET raw=raw WHERE n=1
                RETURNING xmin::text, intake_xid::text, callback, source_position, raw
            """).fetchall()
        assert after == [stored, *envelope]
        reason = "T4_INTAKE_TRANSACTION"
    else:
        action, reason = {"reserve": ("T1", "T4_RESERVATION_TRANSACTION"),
                          "attempt": ("T2", "T4_ATTEMPT_TRANSACTION")}[target]
        assert mark.applied == 0 and economics(prior.account) == (1000, 0, 100, 0)
        assert counts(db) == (0, 0, 0)
        (original, audit, body), = db.execute("""
            SELECT f.xmin::text, a.xmin::text, f.body::text
            FROM oms_fact f JOIN oms_audit a ON a.action=%s
            WHERE f.kind=%s AND f.identity='one'
        """, (action, target)).fetchall()
        assert original == audit
        with db.transaction():
            (changed, after), = db.execute("""
                UPDATE oms_fact SET body=body WHERE kind=%s AND identity='one'
                RETURNING xmin::text, body::text
            """, (target,)).fetchall()
        assert after == body
    assert changed != original
    emit("rewritten", target=target, original_xmin=original, replacement_xmin=changed)
    return reason


def reject_delivery(db, t4, callback, view, fault, schema):
    from psycopg.errors import CheckViolation
    from backend.core.ledger import HistoryError
    from backend.oms.qa03 import observe, settle

    mark = view.cursor
    phase, _, target = fault.partition("-")
    if phase != "receive":
        mark = t4.receive(db, mark, callback)
    prior = replace(view, cursor=mark)
    assert observe(db, t4, mark) == prior
    state, revision = db.execute("SELECT state,revision FROM oms_control").fetchone()
    applied = mark.applied
    assert state["reserved"] == (0 if applied else 10000)
    assert state["status"] == ("FILLED" if applied else "OPEN")
    if target:
        assert phase in ("receive", "settle")
        assert mark.received == (applied if phase == "receive" else applied + 1)
        reason = rewrite_original(db, target, prior)
    elif fault == "rollback":
        # Only in this fresh lab. Reject the OMS audit insert after the batch
        # and spend insert, before the outer transaction can commit.
        db.execute("ALTER TABLE oms_audit ADD CONSTRAINT stop_t4 CHECK (action <> 'T4')")
    elif fault == "rewrite":
        assert applied == 1
        changed = db.execute("UPDATE oms_fact SET body=body WHERE kind='qa03_spend' RETURNING identity")
        assert changed.fetchall() == [(t4.execution_id,)]
    else:
        assert fault in ("receive", "settle")
        reason = "HISTORY_DAMAGED"
        changed = db.execute("UPDATE oms_audit SET after_hash='lost' WHERE action='T2' RETURNING seq")
        assert changed.fetchall() == [(3,)]
    evidence = durable_rows(db)
    if fault == "rollback":
        with pytest.raises(CheckViolation) as exc:
            settle(db, t4, mark)
        assert exc.value.diag.constraint_name == "stop_t4"
    elif fault == "rewrite":
        with pytest.raises(HistoryError, match="^T4_SPEND_TRANSACTION$"):
            settle(db, t4, mark)
    else:
        failure = HistoryError if target else ValueError
        with pytest.raises(failure, match=f"^{reason}$"):
            if phase == "receive":
                t4.receive(db, mark, callback)
            else:
                settle(db, t4, mark)

    with connect(schema) as reader:
        if target:
            # A fresh reader must reject the same retained prefix independently.
            with pytest.raises(HistoryError, match=f"^{reason}$"):
                observe(reader, t4, mark)
        elif fault == "rollback":
            assert observe(reader, t4, mark) == prior
        with reader.transaction():
            reader.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            assert durable_rows(reader) == evidence
            frozen = fault == "settle"
            assert reader.execute("SELECT state,revision,damaged FROM oms_control").fetchall() == [
                (dict(state, frozen=frozen), revision, frozen)]
            assert reader.execute("SELECT received,applied FROM t4_control").fetchall() == [
                (mark.received, applied)]
            assert reader.execute("SELECT count(*) FROM t4_inbox").fetchone() == (mark.received,)
            assert reader.execute("SELECT count(*) FROM t4_receipt").fetchone() == (applied,)
            assert counts(reader) == (min(1, applied), min(1, applied), 0)
    emit("stopped", phase=fault, cursor=asdict(mark), prior_batches=min(1, applied),
         oms_reserved_cents=state["reserved"], frozen=frozen, release_count=0)


def counts(db):
    return db.execute("""
        SELECT (SELECT count(*) FROM t4_batch),
               (SELECT count(*) FROM oms_fact WHERE kind='qa03_spend'),
               (SELECT count(*) FROM oms_fact WHERE kind='release')
    """).fetchone()


def check_uncertain(schema, t4, expected):
    """At most one fresh read. Preserve the original exception even if evidence is lost."""
    from backend.oms.qa03 import observe

    try:
        with connect(schema) as reader:
            view = observe(reader, t4, expected)
    except Exception:
        emit("commit_unknown", expected=asdict(expected), result="UNKNOWN")
    else:
        emit("commit_observed", cursor=asdict(view.cursor), account=view.account)


def deliver(db, source, ticket, book, ctx, plan, qa, count, previous, fault, ordinal, schema,
            *, confirmations=None, first_settlement=read_after_exit):
    from psycopg import Error
    from backend.core.t4 import T4
    from backend.oms.qa03 import observe, settle

    ref = ticket.ref
    e1 = qa["executions"]["E1"]
    report = replace(ctx.session, principal="sim1", role="LOCAL_SIM", operation="REPORT")
    assert existing_access(report, "REPORT", SCOPE)
    qty = int(e1["quantity_delta"])
    with db.transaction():
        locked = store.committed(db)
        anchor, = db.execute("SELECT revision,fingerprint FROM oms_control").fetchall()
        assert anchor[0] == locked.revision == previous.revision
        assert locked.facts == previous.facts and locked.state == previous.state
    fill = source.request("match", (e1["execution_id"], qty, e1["price"]))
    event = decode(fill.raw, "ExecutionReport")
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
    t4 = T4(source.origin, plan.binding_hash, report, source.root, source.config, SESSIONS.get,
            source.cut.checkpoint, qa["initial_state"]["cash"], e1["execution_id"], anchor)
    view = t4.initialize(db)
    assert view.account == book.account() and view.posting is None and not view.receipts
    if confirmations is not None:
        confirmations.start(t4, view.cursor)
    # Keep the returned full IDs in the parent, independent of subsequent reads.
    intake_xids = ()
    assert view.cursor.intake_xids == intake_xids
    for n in range(count):
        if confirmations is not None:
            confirmations.require_prefix(n)
        callback = fill
        if n:
            callback = source.request("replay", int(p["source_sequence"]))
        assert callback == fill and decode(callback.raw, "ExecutionReport") == event
        before = book.account()
        emit("E1", ordinal=n + 1, callback=callback.callback_id, raw=callback.raw.decode(),
             position=callback.position, session=asdict(report))
        if fault and ordinal == n + 1:
            reject_delivery(db, t4, callback, view, fault, schema)
            return None
        try:
            pending = t4.receive(db, view.cursor, callback)
        except Error:
            # No returned xid8. A count alone must leave the outcome UNKNOWN.
            check_uncertain(schema, t4, replace(view.cursor, received=n + 1))
            raise
        assert pending.intake_xids[:-1] == intake_xids
        assert len(pending.intake_xids) == n + 1
        xid = pending.intake_xids[-1]
        assert type(xid) is int and 0 < xid < 2**64 and xid not in intake_xids
        intake_xids += (xid,)
        if confirmations is not None:
            confirmations.retain(pending)
        expected = replace(pending, applied=n + 1, intake_xids=intake_xids)
        if n == 0:
            posted = first_settlement(schema, t4, pending)
        else:
            try:
                result = settle(db, t4, pending)
            except Error:
                check_uncertain(schema, t4, expected)
                raise
            with connect(schema) as reader:
                posted = observe(reader, t4, expected)
            assert posted == result and posted.posting == view.posting
        assert posted.cursor == expected
        assert posted.receipts[:-1] == view.receipts
        assert len({row["transaction_id"] for row in posted.receipts}) == n + 1
        view = replace(posted, cursor=expected)
        receipt = view.receipts[-1]
        # Rebuild the reconciliation projection without another consume.
        book._restore_receipt(callback.raw, callback.callback_id, receipt)
        after = book.account()
        rows = book.audit()
        assert tuple(rows) == view.receipts and after == view.account
        local = committed(db, ticket)
        assert local.revision == previous.revision + n + 1
        assert local.facts == dict(previous.facts, qa03_spend={p["execution_id"]: asdict(view.posting)})
        assert local.state == dict(previous.state, status="FILLED", reserved=0)
        assert counts(db) == (1, 1, 0)
        emit("receipt", receipt=receipt, counters=source.counters,
             owner=local.get("consumed_by"), oms_reserved_cents=local.state["reserved"],
             spend=local.get("qa03_spend", p["execution_id"]), cursor=asdict(view.cursor))
        assert receipt["result"] == ("DUPLICATE" if n else "BOOKED")
        assert len(rows) == receipt["received_sequence"] == n + 1
        assert receipt["before"] == before and receipt["after"] == after
        assert receipt["callback_id"] == fill.callback_id and receipt["event_hash"] == digest(event)
        assert receipt["event_id"] == event["event_id"] and receipt["report_id"] == p["report_id"]
        assert receipt["attempt_id"] == ticket.attempt_id and receipt["execution_id"] == p["execution_id"]
        assert receipt["reservation_id"] == ticket.reservation_id
        assert receipt["epoch"] == ticket.epoch and receipt["intent_hash"] == ticket.order_hash
        assert receipt["decision_hash"] == ticket.grant.decision_hash
        assert receipt["batch"] == (None if n else dict(execution_id=p["execution_id"], shares=qty,
                                                        securities_debit=str(cost), cash_credit=str(cost)))
        delta = tuple(a - b for a, b in zip(economics(after), economics(before), strict=True))
        consumed = Decimal(0) if n else qty * Decimal(qa["intent"]["limit_price"])
        assert delta == ((0, 0, 0, 0) if n else (-cost, qty, -consumed, 1))
        assert -delta[2] - consumed == 0
        emit("difference", cash_usd=delta[0], shares=delta[1], reserved_usd=delta[2],
             batches=delta[3], consumed_usd=consumed, other_decrease_usd=-delta[2] - consumed)
        assert economics(after) == (900, 10, 0, 1)
        assert source.counters == dict(C=1, S=1, calls=("ACCEPTED",))
        if confirmations is not None:
            confirmations.confirm(receipt)
    return fill, p, t4, view


def prepare(case, count, db, ctx, vectors):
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
    return qa, ctx, raw, keys, plan


def run_case(case, count, db, ctx, vectors, root, *, fault=None, ordinal=None, confirmations=None):
    from tests.acceptance.simulator.qa03_confirmation import Confirmations

    schema, = db.execute("SELECT current_schema()").fetchone()
    # Direct callers of deliver (S03/S04) are separate.
    if confirmations is None:
        confirmations = Confirmations(schema)
    assert type(confirmations) is Confirmations and confirmations.schema == schema
    qa, ctx, raw, keys, plan = prepare(case, count, db, ctx, vectors)
    return complete(db, root, qa, ctx, raw, keys, plan, count, confirmations, fault=fault, ordinal=ordinal)


def complete(db, root, qa, ctx, raw, keys, plan, count, confirmations, *, fault=None, ordinal=None,
             before_claim=None, after_claim=None, worker=LEASE, restart=None):
    """Continue from the original committed T1/RECEIVE without projecting another I."""
    from backend.oms.qa03 import observe

    schema = confirmations.schema
    opening = qa["initial_state"]["cash"]
    # H5/H6 repeat the original callback, never the order.
    intent_count = count if restart is None else 1
    with ExitStack() as stack:
        source, ticket = dispatch(db, raw, ctx, plan, stack, root, before_claim=before_claim,
                                  after_claim=after_claim, worker=worker)
        book = open_book(db, source, ticket, ctx, raw, plan, opening)
        baseline = committed(db, ticket)
        for n in range(intent_count):
            if n:
                replay_intent(db, ctx, raw, keys, plan)
            current = committed(db, ticket)
            assert current.facts == baseline.facts and current.state == baseline.state
            assert current.revision == baseline.revision + n
            assert economics(book.account()) == (1000, 0, 100, 0) and not book.audit()
            cut = source_cut(source, ticket, current.revision)
            assert not cut["fills"] and cut["orders"][0]["status"] == "OPEN"
            assert cut["positions"] == [["SYNTH", 0]] and cut["balances"] == [["USD", opening]]
            emit("I", ordinal=n + 1, owner=current.get("consumed_by"), account=book.account())

        delivery = deliver(db, source, ticket, book, ctx, plan, qa, count, current, fault, ordinal, schema,
                           confirmations=confirmations,
                           first_settlement=read_after_exit if restart is None else restart)
        if fault is None:
            fill, payload, t4, view = delivery
            live = source_cut(source, ticket, committed(db, ticket).revision)
        else:
            assert delivery is None
        source.finish()

    # The writer exited. Only the original input, reference and retained tip
    # go into the new read. Compare the response with the pre-exit copy afterwards.
    recovered = source.read((source.cut.checkpoint,))
    assert recovered == source.cut
    if fault is not None:
        # No final barrier, rematch or resubmission after losing OMS history.
        assert recovered.checkpoint.revision == 3 + intent_count
        assert len(filled_streams(recovered)["outcomes"]) == 1
        return
    # One acceptance, one match, and a barrier for mapping, each I and final.
    assert recovered.checkpoint.revision == 4 + intent_count
    ack, trade, _ = recovered.callbacks
    assert trade == fill and int(qa["intent"]["quantity"]) == 10
    streams = filled_streams(recovered)
    assert streams == live
    confirmations.after_exit(count, source.cut.checkpoint)
    with connect(schema) as reader:
        restored = observe(reader, t4, view.cursor, final_checkpoint=recovered.checkpoint)
        assert restored == view
        batch_count, spend_count, release_count = counts(reader)
        assert (batch_count, spend_count, release_count) == (1, 1, 0)
        txns = reader.execute("""
            SELECT i.n, i.xmin::text, i.intake_xid::text, r.xmin::text, a.xmin::text, b.xmin::text, s.xmin::text
            FROM t4_inbox i JOIN t4_receipt r ON i.n=r.n
            JOIN oms_audit a ON a.seq=%s+i.n AND a.action='T4'
            LEFT JOIN t4_batch b ON b.n=i.n
            LEFT JOIN oms_fact s ON s.kind='qa03_spend' AND s.identity=b.execution_id
            ORDER BY i.n
        """, (t4.oms_anchor[0],)).fetchall()
        assert len(txns) == count
        for n, intake, stored, receipt, audit, batch, spend in txns:
            xid = view.cursor.intake_xids[n - 1]
            assert (intake, stored) == (str(xid & 0xffffffff), str(xid))
            assert intake != receipt == audit
            assert (batch, spend) == ((receipt, receipt) if n == 1 else (None, None))
            emit("T4", ordinal=n, intake_xid=stored, intake_xmin=intake, receipt_xid=receipt, audit_xid=audit,
                 batch_xid=batch, spend_xid=spend)
    final = committed(db, ticket)
    assert final.facts == dict(baseline.facts, qa03_spend={payload["execution_id"]: asdict(restored.posting)})
    assert final.state == dict(baseline.state, status="FILLED", reserved=0)
    assert final.get("mapping")["callback"] == ack.callback_id
    assert final.get("mapping")["ack"].encode() == ack.raw
    match, = streams["fills"]
    order, = streams["orders"]
    assert match["binding"] == asdict(ticket)
    assert match["economics"] == {k: v for k, v in payload.items() if k not in ("report_id", "source_sequence")}
    assert order["status"] == "FILLED" and order["leaves"] == 0 and order["cumulative"] == 10
    oracle = qa["oracles"]["filled_once"]
    accepted = [r for r in recovered.records if r["kind"] == "OUTCOME"]
    assert len(accepted) == oracle["submissions"] == 1
    assert accepted[0]["identity"] == ticket.ref and accepted[0]["content"]["state"] == "ACCEPTED"
    assert source.counters["C"] == oracle["calls"] == 1
    assert streams["balances"] == [["USD", oracle["cash"]]]
    assert streams["positions"] == [["SYNTH", int(oracle["position"])]]
    assert sum(row["batch"] is not None for row in book.audit()) == oracle["ledger_business_events"]
    session = replace(ctx.session, operation="RECONCILE", principal="oms", role="RECOVERY")
    assert existing_access(session, "RECONCILE", SCOPE)
    remaining = order["leaves"] * Decimal(json.loads(raw)["payload"]["limit_price"])
    assert remaining == Decimal(oracle["reserved"])
    assert book.reconcile(scope=SCOPE, source=SOURCE, cash=dict(streams["balances"]),
                          shares=str(streams["positions"][0][1]), reserved_usd=f"{remaining:.2f}")
    emit("after_writer_exit", ref=ticket.ref, checkpoint=asdict(recovered.checkpoint),
         callbacks=[dict(asdict(cb), raw=cb.raw.decode()) for cb in recovered.callbacks],
         gateway_calls=source.counters["C"],
         source_acceptances=len(accepted), source_matches=len(streams["fills"]), mapping=final.get("mapping"),
         core=restored.account, durable_t4=batch_count, oms=final.state, reservation_id=ticket.reservation_id,
         reservation_consumed=spend_count, consumed_cents=restored.posting.consumed_cents,
         release_count=release_count,
         audit=db.execute("SELECT * FROM oms_audit ORDER BY seq").fetchall())


def test_s01_local_chain(db, ctx, vectors, tmp_path):
    run_case("S01", 1, db, ctx, vectors, tmp_path / "s01")


def test_s02_local_replays(db, ctx, vectors, tmp_path):
    run_case("S02", 3, db, ctx, vectors, tmp_path / "s02")


@pytest.mark.parametrize("ordinal", [1, 2, 3], ids=["first", "second", "third"])
def test_history_lost_before_booking(db, ctx, vectors, tmp_path, ordinal):
    case, count = ("S01", 1) if ordinal == 1 else ("S02", 3)
    run_case(case, count, db, ctx, vectors, tmp_path / case, fault="receive", ordinal=ordinal)


@pytest.mark.parametrize("ordinal", [1, 2, 3], ids=["first", "second", "third"])
def test_history_lost_after_intake(db, ctx, vectors, tmp_path, ordinal):
    case, count = ("S01", 1) if ordinal == 1 else ("S02", 3)
    run_case(case, count, db, ctx, vectors, tmp_path / case, fault="settle", ordinal=ordinal)


@pytest.mark.parametrize("kind", ["reserve", "attempt"], ids=["reserve", "attempt"])
def test_s01_rewrite_before_receive(db, ctx, vectors, tmp_path, kind):
    run_case("S01", 1, db, ctx, vectors, tmp_path / kind, fault=f"receive-{kind}", ordinal=1)


@pytest.mark.parametrize("kind", ["reserve", "attempt"], ids=["reserve", "attempt"])
def test_s01_rewrite_before_settle(db, ctx, vectors, tmp_path, kind):
    run_case("S01", 1, db, ctx, vectors, tmp_path / kind, fault=f"settle-{kind}", ordinal=1)


def test_s02_rewritten_intake_before_replay(db, ctx, vectors, tmp_path):
    run_case("S02", 3, db, ctx, vectors, tmp_path / "intake", fault="receive-inbox", ordinal=2)


def test_s01_rollback_at_oms_audit(db, ctx, vectors, tmp_path):
    run_case("S01", 1, db, ctx, vectors, tmp_path / "rollback", fault="rollback", ordinal=1)


def test_s02_rewritten_spend_before_duplicate(db, ctx, vectors, tmp_path):
    run_case("S02", 3, db, ctx, vectors, tmp_path / "rewrite", fault="rewrite", ordinal=2)


def test_s01_missing_checkpoint_before_mapping(db, ctx, vectors, tmp_path):
    _, ctx, raw, _, plan = prepare("S01", 1, db, ctx, vectors)
    root = tmp_path / "missing"
    with ExitStack() as stack:
        with pytest.raises(sqlite3.OperationalError, match="unable to open database"):
            dispatch(db, raw, ctx, plan, stack, root, lose_checkpoint=True)
    assert (root / "held.db").is_file() and not (root / "checkpoint.db").exists()
    with db.transaction():
        tx = store.committed(db)
        verify_work(tx, ctx, raw, plan)
        assert tx.revision == 3 and tx.state["status"] == "ATTEMPTED"
        assert tx.get("attempt")["attempt_id"] == tx.get("consumed_by")
        assert tx.get("mapping") is None and tx.get("release") is None
        emit("source_unknown", owner=tx.get("consumed_by"), reserved_cents=tx.state["reserved"],
             durable_source="UNKNOWN", durable_t4="UNKNOWN")
