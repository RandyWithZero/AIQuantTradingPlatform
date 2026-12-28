"""One fresh Ops DB and one original persistent Gateway per explicit terminal node."""

import json
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from uuid import uuid4

import pytest

from backend.core.contracts import Acceptance, SCOPE, SOURCE, amount, decode, digest
from backend.core.ledger import Ledger
from backend.data import outbox
from backend.oms import store
from backend.oms.qa03_terminal import (
    confirm_rejected, confirm_sealed, freeze, local_indexes, require_sealed_history,
)
from backend.risk.model import Inputs, Keys
from backend.simulator import evidence as sim
from backend.simulator.gateway import Gateway
from backend.simulator.proof import project
from tests.acceptance.simulator import qa03_s05 as recovery
from tests.acceptance.simulator import qa03_s06 as workers
from tests.acceptance.simulator import qa03_s07_s08 as ack
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.oms.conftest import connect
from tests.risk.conftest import ctx, vectors  # noqa: F401
from tests.simulator.conftest import inputs, qa  # noqa: F401


@dataclass(frozen=True)
class Run:
    origin: recovery.Origin
    ctx: Inputs
    call: ack.Call
    gateway: Gateway
    local: sim.Local
    review: sim.Review
    fault: str

    def counters(self):
        result = self.gateway.counters("oms")
        code = {"REJECT": "ACCEPTED", "LOSE_ACK": "ACK_LOST", "BEFORE_ACCEPT": "UNKNOWN"}[self.fault]
        assert result == dict(C=1, S=int(self.fault != "BEFORE_ACCEPT"), calls=(code,))
        return result


def _fixture(case):
    raw = q.INPUT.read_bytes()
    assert sha256(raw).hexdigest() == q.CHECKSUM
    fixture = json.loads(raw)
    scenario, = (s for s in fixture["scenarios"] if s["id"] == case)
    assert scenario["input"] == "I"
    assert fixture["initial_state"]["cash"] == "1000.00" and fixture["initial_state"]["positions"] == {"SYNTH": "0"}
    return fixture, scenario


def _start(db, ctx, vectors, root, fixture, fault, resolve=q.SESSIONS.get, *, late=False):
    assert not ctx.portfolio.outstanding
    assert (ctx.portfolio.cash_cents, ctx.portfolio.shares, ctx.portfolio.reserved_cents) == (100000, 0, 0)
    raw, ctx = q.project(fixture, ctx, vectors)
    database = recovery._database(db)
    origin = recovery.Origin(database[3], database, recovery._empty(db, root), raw,
                             Keys(*(str(uuid4()) for _ in range(4))))
    plan = q.issue(db, raw, ctx, origin.keys)
    attempt = q.claim(db, raw, ctx, plan)
    try:
        with store.locked(db, "CALL") as tx:
            config, source, local, review = q.submission(tx, ctx, raw, plan, attempt)
            ticket = source.attempt
            call = ack.Call(workers._session(db).pid, workers._xid(db), plan, config, source,
                            root, q.wire(tx.facts), ack._owners(db))
            if late:
                from backend.simulator.gap import GapGateway

                assert fault == "BEFORE_ACCEPT"
                gateway = GapGateway(config, source, local, review, resolve, source_dir=root)
            else:
                gateway = Gateway(config, source, local, review, resolve, fault=fault, source_dir=root)
            run = Run(origin, ctx, call, gateway, local, review, fault)
            assert gateway.counters("oms") == dict(C=0, S=0, calls=())
            gateway.preflight(ticket.owner, ticket)
            q.check(tx, "H3", ctx, raw, plan, attempt)
            result = gateway.submit(ticket.owner, ticket)
            assert fault == "REJECT" and result.state == "ACCEPTED" and result.ref == call.ref
            cb = result.response
            event = gateway.verify_callback("oms", call.ref, cb)
            payload = event["payload"]
            assert payload["status"] == "REJECTED" and payload["reason_code"] == "SIM_REJECT"
            assert "execution_id" not in payload and "qty_delta" not in payload
            assert freeze(tx, ctx.now, rejection=payload["reason_code"]) == "UNKNOWN"
    except TimeoutError as err:
        assert err.args == ({"LOSE_ACK": "ACK_LOST", "BEFORE_ACCEPT": "UNKNOWN"}[fault],)
        with store.locked(db, "RECOVER") as tx:
            ack._verify(tx, origin, ctx, call, 3)
            assert freeze(tx, ctx.now) == "UNKNOWN"
    else:
        assert recovery._status(db, call.xid) == "committed"
    q.emit("H3", fixture=q.CHECKSUM, fault=fault, attempt=asdict(ticket), call_xid=call.xid,
           database=database, counters=run.counters())
    return run


def _anchor(db):
    row, = db.execute("SELECT xmin::text,revision,fingerprint FROM oms_control").fetchall()
    return row


def _held(tx, run, revision, status="UNKNOWN"):
    call, origin = run.call, run.origin
    assert recovery._database(tx.db) == origin.database
    assert tx.revision == revision and tx.state["status"] == status
    q.verify_work(tx, run.ctx, origin.raw, call.plan, frozen=True)
    assert q.wire(tx.facts) == call.facts and ack._owners(tx.db) == call.owners
    assert tx.get("consumed_by") == tx.get("attempt")["attempt_id"] == call.source.attempt.attempt_id
    assert tx.get("attempt_hash") == digest(tx.get("attempt"))
    assert tx.state["since"] == tx.get("attempt")["claimed_at"] == run.ctx.now
    assert tx.state["watermark"] == tx.state["deliveries"] == 0
    assert tx.db.execute("SELECT to_regclass('t4_batch')").fetchone() == (None,)
    assert tx.db.execute("SELECT count(*) FROM data01.intake").fetchone() == (1,)
    audit = tx.db.execute("SELECT action,result,xmin::text FROM oms_audit ORDER BY seq").fetchall()
    a, b, c = (r[2] for r in audit[:3])
    assert dict(call.owners) == dict(originals=a, reserve=a, binding=a, work=b,
                                    attempt=c, attempt_hash=c, consumed_by=c)
    assert tx.db.execute("SELECT xmin::text FROM data01.intake").fetchall() == [(a,)]
    assert tx.db.execute("SELECT xmin::text FROM data01.delivery").fetchall() == [(b,)]
    assert [r[:2] for r in audit[:3]] == [("T1", "OK"), ("RECEIVE", "OK"), ("T2", "OK")]
    assert len({r[2] for r in audit}) == revision
    if run.fault == "REJECT":
        assert audit[3:] == [("CALL", "UNKNOWN", str(int(call.xid) & 0xffffffff))]
        assert tx.state["reject_reason"] == "SIM_REJECT"
    else:
        assert all(r[:2] == ("RECOVER", "UNKNOWN") for r in audit[3:-1])
        assert audit[-1][:2] == ("RECOVER", status)
    anchor = _anchor(tx.db)
    assert anchor[:2] == (audit[-1][2], revision)
    return anchor


def _read_hold(run, revision=4, status="UNKNOWN"):
    with connect(run.origin.schema) as reader, reader.transaction():
        tx = store.committed(reader)
        anchor = _held(tx, run, revision, status)
        q.emit("HOLD", ref=run.call.ref, anchor=anchor, state=tx.state, counters=run.counters())
        return anchor


def _rejection_reports(run, cut, opening):
    call = run.call
    t = call.source.attempt
    _, decision = call.source.bind()
    assert cut.checkpoint.revision == 1 and cut.outcome.position == 7
    assert cut.outcome == run.gateway.lookup("oms", t.ref) and cut.outcome.state == "ACCEPTED"
    assert cut.callbacks == (cut.outcome.response,) and len(cut.records) == 8
    accepted = Acceptance(SCOPE, SOURCE, t.attempt_id, json.loads(call.facts)["consumed_by"]["one"],
                          t.epoch, cut.outcome.ref, t.order_hash, t.grant.decision_hash,
                          t.grant.authorization_id, t.reservation_id, decision["payload"]["reserved_amount"])
    book = Ledger(intent=call.source.intent, decision=call.source.decision, accepted=accepted,
                  cash={"USD": opening}, live_enabled=False, allow_options=False)
    held = _read_hold(run)
    for n, result in enumerate(("STATUS", "DUPLICATE"), 1):
        cb, = run.gateway.replay("oms", t.ref, (1,))
        assert cb == cut.outcome.response and cb.position == 8
        event = run.gateway.verify_callback("oms", t.ref, cb)
        assert book.consume(cb.raw, source=SOURCE, callback_id=cb.callback_id) == result
        audit = book.audit()
        row = audit[-1]
        assert len(audit) == row["received_sequence"] == n and row["source_sequence"] == "1"
        assert row["callback_id"] == cb.callback_id and row["event_hash"] == digest(event)
        assert row["reason_code"] == "SIM_REJECT" and row["batch"] is row["execution_id"] is None
        view = book.account()
        assert row["after"] == view and view["hold"] == "RECONCILE_REQUIRED"
        assert view["cash"]["USD"] == opening and view["position"]["qty"] == "0"
        assert view["reserved_usd"] == "100.00" and view["batch_count"] == 0
        if n == 2:
            assert row["before"] == view and audit[0]["transaction_id"] != row["transaction_id"]
        assert call.read(cut.checkpoint) == cut and _read_hold(run) == held
        q.emit("REJECT_REPORT", receipt=row, anchor=held)
    return held


def _released(run, proof, cut, xid, prior):
    call = run.call
    with connect(run.origin.schema) as reader, reader.transaction():
        assert recovery._database(reader) == run.origin.database and recovery._status(reader, xid) == "committed"
        tx = store.committed(reader)
        assert tx.revision == 5 and tx.state["status"] == "REJECTED" and tx.state["frozen"] is True
        assert tx.state["reject_reason"] == "SIM_REJECT" and tx.state["watermark"] == 9
        assert tx.state["reserved"] == 0 and tx.state["since"] is None
        assert q.wire({k: v for k, v in tx.facts.items() if k not in ("release", "confirmation")}) == call.facts
        assert q.wire(tx.facts["confirmation"]) == q.wire({"9": asdict(proof)})
        assert tx.facts["release"] == {"one": dict(reservation_id=run.origin.keys.reservation_id,
                                                   amount_minor=10000, reason="REJECTED", watermark=9)}
        owner = str(int(xid) & 0xffffffff)
        assert reader.execute("SELECT kind,identity,xmin::text FROM oms_fact WHERE kind IN "
                              "('confirmation','release') ORDER BY kind").fetchall() == [
            ("confirmation", "9", owner), ("release", "one", owner)]
        assert reader.execute("SELECT kind,xmin::text FROM oms_fact WHERE kind NOT IN "
                              "('confirmation','release') ORDER BY kind").fetchall() == list(call.owners)
        audit, = reader.execute("SELECT action,result,before_hash,snapshot,xmin::text "
                                "FROM oms_audit WHERE seq=5").fetchall()
        assert audit[:3] == ("RECOVER", "REJECTED", prior[2]) and audit[4] == owner
        assert audit[3]["additions"] == [["confirmation", "9"], ["release", "one"]]
        assert _anchor(reader)[:2] == (owner, 5)
        assert call.read(cut.checkpoint) == cut and run.gateway.complete("oms", call.ref, proof, 4) is True
        assert reader.execute("SELECT to_regclass('t4_batch')").fetchone() == (None,)
        return _anchor(reader), q.wire((audit, tx.state, tx.facts)), run.counters()


def _confirm(db, run, held, first, proof, cut):
    with store.locked(db, "RECOVER") as tx:
        db.execute("LOCK TABLE oms_fact, oms_audit, data01.intake, data01.delivery IN SHARE MODE")
        assert _held(tx, run, 4) == held
        assert run.call.read(first.checkpoint) == cut
        xid = workers._xid(db)
        assert confirm_rejected(tx, run.call.source, run.gateway, proof, cut) == "REJECTED"
        assert workers._xid(db) == xid
    return xid


@pytest.mark.parametrize("missing", [False, True], ids=["complete", "missing_fills_page"])
def test_s13_duplicate_reject_h7_release_once(db, ctx, vectors, tmp_path, missing):
    fixture, case = _fixture("S13")
    assert case["actions"] == ["submit", "reject", "repeat_reject", "H7_confirm_rejected", "reread"]
    run = _start(db, ctx, vectors, tmp_path / "S13", fixture, "REJECT")
    call = run.call
    first = call.read()
    held = _rejection_reports(run, first, fixture["initial_state"]["cash"])
    proof = run.gateway.query("oms", call.ref, held[1], omit_page=2 if missing else None)
    cut = call.read(first.checkpoint)
    assert cut.checkpoint.revision == 2 and cut.records[:-1] == first.records
    assert cut.outcome == first.outcome and cut.callbacks == first.callbacks
    streams = project(cut.records, 10)
    if missing:
        assert {page["stream"] for page in proof.pages} == set(streams) - {"fills"}
        with pytest.raises(ValueError) as error:
            _confirm(db, run, held, first, proof, cut)
        assert error.value.args == ("H7_INCOMPLETE",)
        assert _read_hold(run) == held and call.read(cut.checkpoint) == cut
        return
    assert {page["stream"]: page["rows"] for page in proof.pages} == streams and len(proof.pages) == 7
    assert streams["orders"] == [dict(ref=call.ref, order="O1", status="REJECTED",
                                      status_at=8, cumulative=0, leaves=10)]
    assert streams["fills"] == streams["corrections"] == [] and streams["unsettled"] == [["USD", "0.00"]]
    assert streams["balances"] == [["USD", "1000.00"]] and streams["positions"] == [["SYNTH", 0]]
    xid = _confirm(db, run, held, first, proof, cut)
    original = _released(run, proof, cut, xid, held)
    again = run.gateway.reread("oms", call.ref, 9)
    assert again == proof and _released(run, again, cut, xid, held) == original
    assert fixture["oracles"][case["oracle"]] == dict(
        calls=1, submissions=1, ledger_business_events=0, cash="1000.00", position="0", reserved="0.00", releases=1)
    q.emit("S13_RELEASE", ref=call.ref, key=run.origin.keys.reservation_id,
           proof=digest(asdict(again)), xid=xid, anchor=original[0], counters=original[2])


def _second(fixture, origin):
    spec = fixture["intent_J"]
    assert spec == dict(copy="I", idempotency_key="qa-sim-a-j-002", authorization_alias="A2")
    event = json.loads(origin.raw)
    event["event_id"] = str(uuid4())
    body = event["payload"]
    body.update(intent_id=str(uuid4()), idempotency_key=spec["idempotency_key"])
    body.pop("intent_hash")
    body["intent_hash"] = digest(dict(environment=SCOPE[0], account_id=SCOPE[1], payload=body))
    raw = q.wire(event)
    assert outbox.canonical_intent(decode(raw, "OrderIntent")) == body
    keys = Keys(*(str(uuid4()) for _ in range(4)))
    assert set(asdict(keys).values()).isdisjoint(asdict(origin.keys).values())
    return raw, keys


def _challenge(db, run, anchor, status, now, second):
    """Both keys on I must replay. J must reach the actual frozen account check."""
    origin, call = run.origin, run.call
    with db.transaction():
        tx = store.committed(db)
        assert _held(tx, run, anchor[1], status) == anchor and tx.state["last_time"] == now
        portfolio = replace(run.ctx.portfolio, reserved_cents=tx.state["reserved"],
                            outstanding=(replace(call.plan.reservation, state=tx.state["status"]),))
        current = replace(run.ctx, portfolio=portfolio, now=now, frozen=tx.state["frozen"])
        replay = q.propose(db, origin.raw, current, origin.keys)
        assert replay.verdict.reasons == ("REPLAY",) and replay.replay_id == call.ref
        assert replay.decision is replay.issuance is replay.reservation is replay.binding_hash is None
        assert q.wire(outbox.replay(db, SCOPE, json.loads(origin.raw))) == call.plan.decision
    assert _read_hold(run, anchor[1], status) == anchor
    raw, keys = second
    identity = json.loads(raw)["payload"]
    assert identity["intent_id"] != call.ref and identity["idempotency_key"] != call.source.attempt.key
    attempts = []

    def before(tx):
        assert _held(tx, run, anchor[1], status) == anchor
        seen = q.read_intake(tx.db, raw)
        assert seen.by_key == seen.by_id == ()
        attempts.append(workers._xid(tx.db))

    with pytest.raises(ValueError) as denied:
        q.issue(db, raw, current, keys, locked_check=before)
    assert denied.value.args == ("ACCOUNT_FROZEN",)
    xid, = attempts
    assert recovery._status(db, xid) == "aborted" and _read_hold(run, anchor[1], status) == anchor
    q.emit("FROZEN_J", now=now, status=status, replay=replay.replay_id, anchor=anchor,
           request=identity, xid=xid, reason=denied.value.args, counters=run.counters())


def test_s14_accepted_ack_lost_three_timeouts(db, ctx, vectors, tmp_path):
    fixture, case = _fixture("S14")
    branch, = (v for v in case["variants"] if v["branch"] == "accepted")
    assert branch["actions"] == ["submit", "source_accept_I", "drop_ack"] + [
        "timeout_H7", "replay_I", "attempt_new_J"] * 3
    assert branch["timeout_ms"] == [0, 29999, 30000]
    assert branch["states"] == ["UNKNOWN", "UNKNOWN", "NEEDS_REVIEW"]
    run = _start(db, ctx, vectors, tmp_path / "accepted", fixture, "LOSE_ACK")
    call, gateway = run.call, run.gateway
    with pytest.raises(ConnectionError) as disconnected:
        gateway.lookup("oms", call.ref)
    assert disconnected.value.args == ("DISCONNECTED",)
    first = call.read()
    assert first.checkpoint.revision == 1 and len(first.records) == first.outcome.position == 7
    assert first.outcome.state == "ACCEPTED" and first.outcome.ref == call.ref
    cb, = first.callbacks
    assert first.outcome.response == cb and cb.position == 7
    assert decode(cb.raw, "ExecutionReport")["payload"]["status"] == "ACK"
    streams = project(first.records, 10)
    assert streams["orders"] == [dict(ref=call.ref, order="O1", status="OPEN", status_at=None,
                                      cumulative=0, leaves=10)]
    assert streams["fills"] == [] and streams["balances"] == [["USD", "1000.00"]]
    assert streams["positions"] == [["SYNTH", 0]]
    second = _second(fixture, run.origin)
    anchor = _read_hold(run)
    for at, expected in zip(branch["timeout_ms"], branch["states"], strict=True):
        now = sim.timestamp(at)
        with store.locked(db, "RECOVER") as tx:
            assert _held(tx, run, anchor[1]) == anchor
            gateway.refresh("venue", run.local, replace(run.review, now=at, connected=True,
                                                        frozen=tx.state["frozen"], unknown_since=0))
            with pytest.raises(TimeoutError) as timeout:
                gateway.query("oms", call.ref, tx.revision, timeout=True)
            assert timeout.value.args == ("H7_TIMEOUT",)
            assert gateway.lookup("oms", call.ref) == first.outcome
            assert call.read(first.checkpoint) == first
            assert freeze(tx, now) == expected
        anchor = _read_hold(run, anchor[1] + 1, expected)
        _challenge(db, run, anchor, expected, now, second)
        assert call.read(first.checkpoint) == first
    assert fixture["oracles"][branch["oracle"]] == dict(
        calls=1, submissions=1, ledger_business_events=0, cash="1000.00", position="0", reserved="100.00", releases=0)
    q.emit("S14_PENDING", checkpoint=asdict(first.checkpoint), anchor=anchor, counters=run.counters())


def _sealed_hold(db, run, anchor, snapshot, before, current, reason):
    with pytest.raises(ValueError) as blocked:
        with store.locked(db, "RECOVER") as tx:
            assert _held(tx, run, 4) == anchor
            fresh = run.call.read(before.checkpoint)
            assert fresh == current
            require_sealed_history(tx, run.call.source, run.gateway, snapshot, before, fresh)
    assert blocked.value.args == (reason,)
    assert _read_hold(run) == anchor
    q.emit("SEALED_HOLD", reason=reason, watermark=snapshot.watermark, anchor=anchor)


def test_s14_sealed_no_late_commit_holds(db, ctx, vectors, tmp_path, inputs):
    """Negative control only. A hole in a transport copy cannot prove a late commit."""
    fixture, case = _fixture("S14")
    branch, = (v for v in case["variants"] if v["branch"] == "sealed_unaccepted")
    assert branch["initial_committed"] == [2, 3] and branch["initial_watermark"] == 0
    assert branch["actions"] == ["call_once", "seal_no_acceptance", "H7_gap", "replay_I",
                                 "attempt_new_J", "commit_1", "reread_old", "read_new",
                                 "recheck_under_lock", "reread"]
    # Only the pre-existing simulator session resolver. Never import another test's ticket.
    run = _start(db, ctx, vectors, tmp_path / "sealed", fixture, "BEFORE_ACCEPT", inputs["resolve"])
    call, gateway = run.call, run.gateway
    anchor = _read_hold(run)
    with pytest.raises(ValueError) as pending:
        call.read()
    assert pending.value.args == ("SOURCE_UNDECIDED",)
    assert gateway.lookup("oms", call.ref) is None and gateway.fence_reason("oms") == "UNKNOWN"
    result = gateway.seal("recover", call.source.attempt)
    sealed = call.read()
    assert sealed.checkpoint.revision == 1 and sealed.outcome == result
    assert result.state == "SEALED_UNACCEPTED" and result.position == branch["sealed_at"] == 2
    assert result.order_id is result.response is None and sealed.callbacks == ()
    assert [(r["position"], r["kind"]) for r in sealed.records] == [(1, "MARKER"), (2, "OUTCOME")]
    assert _read_hold(run) == anchor
    # Keep this as an explicit counterexample: position 1 is ALREADY durable.
    old = gateway.query("oms", call.ref, anchor[1], omit_position=1)
    cut = call.read(sealed.checkpoint)
    assert cut.records[:-1] == sealed.records and cut.callbacks == () and cut.outcome == result
    assert cut.checkpoint.revision == 2 and cut.records[-1]["kind"] == "BARRIER"
    assert [r["position"] for r in cut.records] == [1, 2, 3]
    assert old.records == list(cut.records[1:]) and old.watermark == 0
    assert gateway.complete("oms", call.ref, old, anchor[1]) is False
    _sealed_hold(db, run, anchor, old, sealed, cut, "H7_INCOMPLETE")
    _challenge(db, run, anchor, "UNKNOWN", run.ctx.now, _second(fixture, run.origin))
    full = gateway.reread("oms", call.ref, branch["barrier"])
    with db.transaction():
        tx = store.committed(db)
        assert _held(tx, run, 4) == anchor
        assert gateway.complete("oms", call.ref, old, anchor[1]) is False
        assert gateway.complete("oms", call.ref, full, anchor[1]) is True
        assert full.watermark == 3 and full.records == list(cut.records)
        streams = project(cut.records, 10)
        assert list(streams) == branch["complete_streams"]
        assert streams["orders"] == streams["fills"] == streams["corrections"] == []
        assert streams["positions"] == [["SYNTH", 0]] and streams["balances"] == [["USD", "1000.00"]]
        assert call.read(cut.checkpoint) == cut
    _sealed_hold(db, run, anchor, old, sealed, cut, "H7_INCOMPLETE")
    _sealed_hold(db, run, anchor, full, sealed, cut, "NO_LATE_COMMIT")
    q.emit("S14_BLOCKED_NO_LATE_COMMIT", seal=asdict(sealed.checkpoint), head=asdict(cut.checkpoint),
           source_positions=[r["position"] for r in cut.records], reserved=10000, counters=run.counters())


def _gap(call, resolve, head=None, **options):
    from backend.simulator.gap import read_gap

    return read_gap(call.root, call.config, call.source, resolve, "oms", call.ref,
                    retained=() if head is None else (head,), **options)


def _sealed_check(db, run, resolve, anchor, pending, old, latest, proof, *, damage=None, stop=None):
    call = run.call
    try:
        with store.locked(db, "RECOVER") as tx:
            db.execute("LOCK TABLE oms_fact, oms_audit, data01.intake, data01.delivery IN SHARE MODE")
            assert _held(tx, run, 4) == anchor
            xid = workers._xid(db)
            head = latest.checkpoint
            assert _gap(call, resolve, head, as_of=pending.checkpoint) == pending
            before = _gap(call, resolve, head, as_of=old.checkpoint)
            current = _gap(call, resolve, head)
            assert before == old and current == latest
            orders, mapped = local_indexes(db)
            assert orders == mapped == ()
            # Change only the mapped observation crossing the locked release boundary.
            if damage == "mapped_unreadable":
                mapped = None
            elif damage == "mapped_present":
                mapped = (call.ref,)
            outcome = confirm_sealed(tx, call.source, run.gateway, proof, before, current,
                                     run.ctx.portfolio, orders, mapped)
            assert stop is None and outcome == "SEALED_UNACCEPTED"
            assert workers._xid(db) == xid
    except ValueError as err:
        if stop is None or err.args != (stop,):
            raise
        assert recovery._status(db, xid) == "aborted"
        assert _read_hold(run) == anchor and _gap(call, resolve, head) == latest
        q.emit("S14_HOLD", reason=stop, head=asdict(head), watermark=proof.watermark,
               xid=xid, anchor=anchor, frozen=True, reserved=10000, releases=0)
        return
    return xid


def _sealed_readback(run, resolve, anchor, latest, proof, xid):
    call = run.call
    with connect(run.origin.schema) as reader, reader.transaction():
        assert recovery._database(reader) == run.origin.database
        assert recovery._status(reader, xid) == "committed"
        tx = store.committed(reader)
        owner = str(int(xid) & 0xffffffff)
        control = _anchor(reader)
        assert control[:2] == (owner, 5) and tx.revision == 5
        assert local_indexes(reader) == ((), ()) and not outbox.pending(reader, SCOPE)
        assert reader.execute("""
            SELECT to_regclass('t4_control'), to_regclass('t4_inbox'), to_regclass('t4_receipt'),
                   to_regclass('t4_batch'), to_regclass('t4_ack_slot')
        """).fetchone() == (None,) * 5
        audit = reader.execute("SELECT seq,action,result,before_hash,after_hash,snapshot,xmin::text "
                               "FROM oms_audit ORDER BY seq").fetchall()
        assert len(audit) == 5 and audit[-2][4] == anchor[2] and audit[-2][6] == anchor[0]
        assert audit[-1][:5] == (5, "RECOVER", "SEALED_UNACCEPTED", anchor[2], control[2])
        assert audit[-1][6] == owner and len({r[6] for r in audit}) == 5
        assert audit[-1][5]["additions"] == [["confirmation", "3"], ["release", "one"]]
        expected = dict(audit[-2][5]["state"], reserved=0, since=None, watermark=3, status="SEALED_UNACCEPTED")
        assert tx.state["frozen"] is True and q.wire(tx.state) == q.wire(expected)
        assert reader.execute("SELECT kind,identity,xmin::text FROM oms_fact "
                              "WHERE kind IN ('release','confirmation') ORDER BY kind").fetchall() == [
            ("confirmation", "3", owner), ("release", "one", owner)]
        assert reader.execute("SELECT kind,xmin::text FROM oms_fact WHERE kind NOT IN "
                              "('release','confirmation') ORDER BY kind").fetchall() == list(call.owners)
        facts = json.loads(call.facts)
        facts["confirmation"] = {"3": dict(proof=asdict(proof), head=asdict(latest.checkpoint),
                                            commits=[c.commit_id for c in latest.commits])}
        facts["release"] = {"one": dict(reservation_id=run.origin.keys.reservation_id,
                                        amount_minor=10000, reason="SEALED_UNACCEPTED", watermark=3)}
        assert q.wire(tx.facts) == q.wire(facts)
        assert _gap(call, resolve, latest.checkpoint) == latest
        assert run.gateway.complete("oms", call.ref, proof, anchor[1]) is True
        return control, q.wire((audit, tx.state, tx.facts)), run.counters()


@pytest.mark.parametrize("damage,reason", [(None, None), ("mapped_unreadable", "MAPPED_UNAVAILABLE"),
                                            ("mapped_present", "MAPPED_PRESENT")],
                         ids=["complete", "mapped_unreadable", "mapped_present"])
def test_s14_sealed_late_commit(db, ctx, vectors, tmp_path, inputs, damage, reason):
    fixture, case = _fixture("S14")
    branch, = (v for v in case["variants"] if v["branch"] == "sealed_unaccepted")
    assert branch["actions"] == ["call_once", "seal_no_acceptance", "H7_gap", "replay_I",
                                 "attempt_new_J", "commit_1", "reread_old", "read_new",
                                 "recheck_under_lock", "reread"]
    resolve = inputs["resolve"]
    run = _start(db, ctx, vectors, tmp_path / "late", fixture, "BEFORE_ACCEPT", resolve, late=True)
    call, gateway = run.call, run.gateway
    ticket = call.source.attempt
    anchor = _read_hold(run)
    pending = _gap(call, resolve)
    p, = pending.commits
    assert p.phase == "PENDING" and p.attempt == ticket and p.pending_id == p.commit_id
    assert pending.outcome is None and pending.records == pending.callbacks == ()
    assert gateway.fence_reason("oms") == "UNKNOWN"
    with pytest.raises(ValueError, match="^SOURCE_UNDECIDED$"):
        _ = pending.acceptances
    with db.transaction():
        tx = store.committed(db)
        assert _held(tx, run, 4) == anchor
        result = gateway.seal("recover", ticket, revision=tx.revision, pending=pending.checkpoint)
    old = _gap(call, resolve, pending.checkpoint)
    assert old.commits[:1] == pending.commits and old.outcome == result
    assert result.state == "SEALED_UNACCEPTED" and result.position == branch["sealed_at"] == 2
    assert result.ref == ticket.ref and result.order_id is result.response is None
    assert old.acceptances == 0 and old.callbacks == ()
    assert [r["position"] for r in old.records] == branch["initial_committed"] == [2, 3]
    gap = gateway.query("oms", ticket.ref, anchor[1])
    assert gap == old.snapshot() and gap.watermark == branch["initial_watermark"] == 0
    _sealed_check(db, run, resolve, anchor, pending, old, old, gap, stop="H7_INCOMPLETE")
    _challenge(db, run, anchor, "UNKNOWN", run.ctx.now, _second(fixture, run.origin))

    gateway.commit_marker("venue", ticket, sealed=old.checkpoint)
    historical = _gap(call, resolve, old.checkpoint, as_of=old.checkpoint)
    assert historical == old and historical.snapshot() == gap
    latest = _gap(call, resolve, old.checkpoint)
    assert [cut.checkpoint.revision for cut in (pending, old, latest)] == [1, 2, 3]
    assert latest.commits[:2] == old.commits and latest.outcome == old.outcome
    assert [tuple(r["position"] for r in c.rows) for c in latest.commits] == [(), (2, 3), (1,)]
    assert len({c.commit_id for c in latest.commits}) == 3
    assert all(c.pending_id == p.commit_id and c.attempt == ticket for c in latest.commits)
    assert latest.acceptances == 0 and latest.callbacks == ()
    q.emit("S14_SOURCE", ref=call.ref, commits=[(c.phase, c.commit_id) for c in latest.commits],
           pending=p.commit_id, head=asdict(latest.checkpoint), counters=run.counters())
    _sealed_check(db, run, resolve, anchor, pending, old, latest, historical.snapshot(), stop="H7_INCOMPLETE")
    proof = gateway.query("oms", ticket.ref, anchor[1])
    assert proof == latest.snapshot() and proof.watermark == branch["new_watermark"] == branch["barrier"] == 3
    assert [page["stream"] for page in proof.pages] == branch["complete_streams"]
    xid = _sealed_check(db, run, resolve, anchor, pending, old, latest, proof, damage=damage, stop=reason)
    if reason:
        assert xid is None and _read_hold(run) == anchor
        return
    first = _sealed_readback(run, resolve, anchor, latest, proof, xid)
    again = gateway.reread("oms", ticket.ref, 3)
    assert again == proof and _sealed_readback(run, resolve, anchor, latest, again, xid) == first
    _, state, facts = json.loads(first[1])
    streams = {p["stream"]: p["rows"] for p in again.pages}
    assert first[2]["S"] == latest.acceptances == 0 and "qa03_spend" not in facts
    economics = dict(calls=first[2]["C"], submissions=first[2]["S"],
                     ledger_business_events=len(facts.get("qa03_spend", {})),
                     cash=streams["balances"][0][1], position=str(streams["positions"][0][1]),
                     reserved=amount(state["reserved"]), releases=len(facts["release"]))
    assert economics == fixture["oracles"][branch["oracle"]]
    q.emit("S14_RELEASE", ref=call.ref, reservation=ticket.reservation_id, xid=xid, anchor=first[0],
           proof=digest(asdict(proof)), counters=first[2], economics=economics, frozen=state["frozen"])
