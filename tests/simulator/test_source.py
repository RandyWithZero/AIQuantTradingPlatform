"""Original S01/S02 at the source boundary only. No OMS or ledger stand-ins."""
from contextlib import closing, contextmanager
from dataclasses import asdict, replace
import json
from multiprocessing import get_context
from shutil import copytree
import sqlite3

import pytest

from backend.core.contracts import SCOPE, decode, digest
from backend.simulator import source
from backend.simulator.gateway import Gateway
from backend.simulator.proof import project
from backend.simulator.source import read_committed


@pytest.fixture
def original(inputs, qa):
    # Bind the standalone T2 fixture to I's actual v2 business fields.
    sample = qa["intent"]
    assert (sample["environment"], sample["account"]) == SCOPE
    assert qa["authorization"]["intent_alias"] == sample["alias"] == "I"
    old = inputs["origin"]
    signal, intent, decision = map(json.loads, (old.signal, old.intent, old.decision))
    for event in (signal, intent):
        event["payload"].update(strategy_version=sample["strategy_version"],
                                evidence_snapshot=sample["evidence_snapshot"])
    order = intent["payload"]
    assert order["qty"] == signal["payload"]["target_qty"] == sample["quantity"]
    assert order["instrument_id"] == sample["instrument"]
    assert order["limit_price"] == sample["limit_price"]
    order["idempotency_key"] = sample["idempotency_key"]
    del order["intent_hash"]
    order["intent_hash"] = digest(dict(environment=SCOPE[0], account_id=SCOPE[1], payload=order))
    decision["payload"]["intent_hash"] = order["intent_hash"]
    grant = replace(old.attempt.grant, decision_hash=digest(decision))
    ticket = replace(old.attempt, key=order["idempotency_key"], order_hash=order["intent_hash"], grant=grant)
    origin = replace(old, signal=json.dumps(signal).encode(), intent=json.dumps(intent).encode(),
                     decision=json.dumps(decision).encode(), attempt=ticket,
                     grant_digest=digest(asdict(grant)), attempt_digest=digest(asdict(ticket)))
    return dict(inputs, origin=origin, local=replace(inputs["local"], attempts=(ticket,), issued=grant),
                review=replace(inputs["review"], reviewed_attempt=origin.attempt_digest))


def read(root, inputs, *, retained=(), session="oms"):
    origin = inputs["origin"]
    return read_committed(root, inputs["config"], origin, inputs["resolve"], session,
                          origin.attempt.ref, retained=retained)


def _scenario(root, inputs, qa, case, count):
    scenario, = (s for s in qa["scenarios"] if s["id"] == case)
    assert scenario["input"] == "I" and scenario["oracle"] == "filled_once"
    assert scenario["actions"] == ["submit"] + ["replay_same_intent"] * (count - 1) + ["E1"] * count
    gateway = Gateway(**inputs, source_dir=root)
    ticket = inputs["origin"].attempt
    ref = ticket.ref
    gateway.preflight(ticket.owner, ticket)
    accepted = gateway.submit(ticket.owner, ticket)
    first = read(root, inputs)
    assert first.outcome == accepted and first.callbacks == (accepted.response,)
    assert first.checkpoint.revision == 1 and accepted.position == 7
    assert decode(accepted.response.raw, "ExecutionReport")["payload"]["status"] == "ACK"
    # A replayed I resolves to the already accepted R. It never enters submit again.
    prior = first.checkpoint
    for revision in range(count):
        found = read(root, inputs, retained=(prior,))
        prior = found.checkpoint
        assert found.outcome == accepted == gateway.lookup("oms", ref)
        assert found.callbacks == first.callbacks
        snapshot = gateway.query("oms", ref, revision)
        assert gateway.complete("oms", ref, snapshot, revision)
    e1 = qa["executions"]["E1"]
    assert e1["order_alias"] == "I"
    fill = gateway.match("venue", ref, e1["execution_id"], int(e1["quantity_delta"]), e1["price"])
    deliveries = [fill]
    for _ in range(count - 1):
        callback, = gateway.replay("oms", ref, (2,))
        deliveries.append(callback)
    assert deliveries == [fill] * count
    assert gateway.counters("oms") == dict(C=1, S=1, calls=("ACCEPTED",))
    committed = read(root, inputs, retained=(prior,))
    assert committed.checkpoint.revision == 2 + count
    assert committed.callbacks == gateway.replay("oms", ref)
    ack, trade, done = committed.callbacks
    assert (ack, trade) == (accepted.response, fill)
    assert decode(done.raw, "ExecutionReport")["payload"]["status"] == "FILLED"
    assert sum(row["kind"] == "OUTCOME" for row in committed.records) == 1
    view = project(committed.records, 10)
    execution, = view["fills"]
    assert execution["economics"]["execution_id"] == e1["execution_id"]
    assert execution["position"] == fill.position
    assert view["balances"] == [["USD", "900.00"]] and view["positions"] == [["SYNTH", 10]]
    return accepted, gateway.replay("oms", ref), committed.checkpoint


def test_s01_source_commit(tmp_path, original, qa):
    _scenario(tmp_path / "s01", original, qa, "S01", 1)


def _write_s02(root, inputs, qa, output):
    with output:
        output.send(_scenario(root, inputs, qa, "S02", 3))


def test_s02_three_deliveries_after_writer_exit(tmp_path, original, qa):
    root = tmp_path / "s02"
    ctx = get_context("spawn")
    receive, send = ctx.Pipe(duplex=False)
    child = ctx.Process(target=_write_s02, args=(root, original, qa, send))
    child.start()
    send.close()
    try:
        with receive:
            assert receive.poll(30)
            accepted, events, mark = receive.recv()
        child.join(30)
        assert child.exitcode == 0
    finally:
        if child.is_alive():
            child.terminate()
            child.join()
    # No live Gateway, envelope, or callback is passed into recovery.
    cut = read(root, original, retained=(mark,))
    assert cut.outcome == accepted and cut.callbacks == events
    assert cut.callbacks[1].raw == events[1].raw
    assert read(root, original, retained=(mark,)) == cut
    with pytest.raises(FileExistsError):
        Gateway(**original, source_dir=root)


def test_ack_lost_has_one_durable_result(tmp_path, inputs, ticket):
    root = tmp_path / "lost"
    gateway = Gateway(**inputs, source_dir=root, fault="LOSE_ACK")
    with pytest.raises(TimeoutError, match="ACK_LOST"):
        gateway.submit(ticket.owner, ticket)
    cut = read(root, inputs)
    assert cut.outcome.state == "ACCEPTED" and cut.callbacks == (cut.outcome.response,)
    assert len(cut.records) == cut.outcome.position == 7
    assert gateway.counters("oms") == dict(C=1, S=1, calls=("ACK_LOST",))


def test_missing_checkpoint_stops_writer(tmp_path, inputs, ticket, fill):
    root = tmp_path / "missing"
    gateway = Gateway(**inputs, source_dir=root)
    gateway.submit(ticket.owner, ticket)
    cut = read(root, inputs)
    mark = root / "checkpoint.db"
    saved = mark.rename(tmp_path / "held")
    with pytest.raises(sqlite3.Error):
        read(root, inputs)
    with pytest.raises(sqlite3.Error):
        fill(gateway, "E1")
    assert not mark.exists()
    saved.rename(mark)
    with pytest.raises(ValueError, match="SOURCE_STOPPED"):
        fill(gateway, "E1")
    assert read(root, inputs, retained=(cut.checkpoint,)) == cut


def test_old_prefix_cannot_replace_newer_match(tmp_path, inputs, ticket, fill):
    root = tmp_path / "source"
    gateway = Gateway(**inputs, source_dir=root)
    gateway.submit(ticket.owner, ticket)
    old = copytree(root, tmp_path / "earlier")
    event = fill(gateway, "E1")
    cut = read(root, inputs)
    assert fill(gateway, "E1") == event and read(root, inputs, retained=(cut.checkpoint,)) == cut
    with pytest.raises(ValueError, match="SOURCE_REGRESSED"):
        read(old, inputs, retained=(cut.checkpoint,))
    with closing(sqlite3.connect(root / "source.db")) as db, db:
        db.execute("DELETE FROM frames WHERE rev=2")
    with pytest.raises(ValueError, match="SOURCE_CHECKPOINT"):
        read(root, inputs)
    with pytest.raises(ValueError, match="SOURCE_CHECKPOINT"):
        fill(gateway, "E1")


def test_source_requires_original_authority_and_ticket(tmp_path, inputs, ticket):
    root = tmp_path / "bound"
    gateway = Gateway(**inputs, source_dir=root)
    with pytest.raises(ValueError, match="SOURCE_UNDECIDED"):
        read(root, inputs)
    gateway.submit(ticket.owner, ticket)
    with pytest.raises(PermissionError):
        read(root, inputs, session="other")
    with pytest.raises(ValueError, match="SOURCE_REFERENCE"):
        read_committed(root, inputs["config"], inputs["origin"], inputs["resolve"], "oms", "J",
                       retained=())
    with pytest.raises(ValueError, match="SOURCE_NO_CHECKPOINT"):
        read(root, inputs, retained=(None,))
    changed = replace(ticket, attempt_id="other")
    other = replace(inputs["origin"], attempt=changed, attempt_digest=digest(asdict(changed)))
    with pytest.raises(ValueError, match="SOURCE_GAP"):
        read(root, dict(inputs, origin=other))


def test_sealed_attempt_has_no_acceptance_or_callback(tmp_path, inputs, ticket):
    root = tmp_path / "sealed"
    gateway = Gateway(**inputs, source_dir=root, fault="BEFORE_ACCEPT")
    with pytest.raises(TimeoutError, match="UNKNOWN"):
        gateway.submit(ticket.owner, ticket)
    with pytest.raises(ValueError, match="SOURCE_UNDECIDED"):
        read(root, inputs)
    sealed = gateway.seal("recover", ticket)
    cut = read(root, inputs)
    assert cut.outcome == sealed and sealed.state == "SEALED_UNACCEPTED"
    assert sealed.position == 2 and sealed.response is None and cut.callbacks == ()
    assert gateway.counters("oms") == dict(C=1, S=0, calls=("UNKNOWN",))


@pytest.mark.parametrize("loss", ["BEFORE_COMMIT", "AFTER_COMMIT"])
def test_interrupted_match_stops_writer(tmp_path, inputs, ticket, fill, monkeypatch, loss):
    root = tmp_path / "interrupted"
    gateway = Gateway(**inputs, source_dir=root)
    gateway.submit(ticket.owner, ticket)
    first = read(root, inputs)
    transaction = source._transaction

    @contextmanager
    def interrupted(directory, mode):
        with transaction(directory, mode) as db:
            yield db
            if mode == "rw" and loss == "BEFORE_COMMIT":
                raise OSError(loss)
        if mode == "rw" and loss == "AFTER_COMMIT":
            raise OSError(loss)

    monkeypatch.setattr(source, "_transaction", interrupted)
    with pytest.raises(OSError, match=loss):
        fill(gateway, "E1")
    found = read(root, inputs, retained=(first.checkpoint,))
    if loss == "BEFORE_COMMIT":
        assert found == first
    else:
        assert found.outcome == first.outcome and len(found.callbacks) == 3
        trade, = project(found.records, 10)["fills"]
        assert trade["economics"]["execution_id"] == "qa-e1"
    with pytest.raises(ValueError, match="SOURCE_STOPPED"):
        gateway.match("venue", ticket.ref, "another", 10, "10.00")
    assert read(root, inputs, retained=(found.checkpoint,)) == found
