"""One fresh Ops DB and one original persistent Gateway per explicit terminal node."""

import json
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from uuid import uuid4

import pytest

from backend.core.contracts import Acceptance, SCOPE, SOURCE, decode, digest
from backend.core.ledger import Ledger
from backend.data import outbox
from backend.oms import store
from backend.oms.qa03_terminal import confirm_rejected, freeze
from backend.risk.model import Keys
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


@dataclass(frozen=True)
class Run:
    origin: recovery.Origin
    ctx: object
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
    qa = json.loads(raw)
    scenario, = (s for s in qa["scenarios"] if s["id"] == case)
    assert scenario["input"] == "I"
    assert qa["initial_state"]["cash"] == "1000.00" and qa["initial_state"]["positions"] == {"SYNTH": "0"}
    return qa, scenario


def _start(db, ctx, vectors, root, qa, fault, resolve=q.SESSIONS.get):
    assert not ctx.portfolio.outstanding
    assert (ctx.portfolio.cash_cents, ctx.portfolio.shares, ctx.portfolio.reserved_cents) == (100000, 0, 0)
    raw, ctx = q.project(qa, ctx, vectors)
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
    qa, case = _fixture("S13")
    assert case["actions"] == ["submit", "reject", "repeat_reject", "H7_confirm_rejected", "reread"]
    run = _start(db, ctx, vectors, tmp_path / "S13", qa, "REJECT")
    call = run.call
    first = call.read()
    held = _rejection_reports(run, first, qa["initial_state"]["cash"])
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
    assert qa["oracles"][case["oracle"]] == dict(calls=1, submissions=1, ledger_business_events=0,
                                                cash="1000.00", position="0", reserved="0.00", releases=1)
    q.emit("S13_RELEASE", ref=call.ref, key=run.origin.keys.reservation_id,
           proof=digest(asdict(again)), xid=xid, anchor=original[0], counters=original[2])
