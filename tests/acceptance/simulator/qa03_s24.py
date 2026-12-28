"""S24. One persistent local Gateway, one mapped I. Count instance and durable batches separately."""

import json
from dataclasses import asdict, replace
from hashlib import sha256
from uuid import uuid4

import pytest

from backend.core.contracts import SCOPE, SOURCE, decode, digest
from backend.core.ledger import HistoryError
from backend.core.t4 import T4
from backend.oms import store
from backend.risk.dispatch import existing_access
from backend.risk.model import Keys
from backend.simulator.source import read_committed
from tests.acceptance.simulator import qa03_s05 as recovery
from tests.acceptance.simulator import qa03_s11_s12 as parts
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.oms.conftest import connect
from tests.risk.conftest import ctx, vectors  # noqa: F401


# #10's synthetic OMS session, scoped to this gateway. Keep the shared sessions unchanged.
SESSIONS = dict(q.SESSIONS, oms=(q.sim.DOMAIN, frozenset({"read", "cancel"}), "oms"))
LABELS = ("ACK", "P1", "PARTIAL", "CANCEL_PENDING", "P2", "FILLED")
POSITIONS = (7, 8, 8, 8, 9, 10)


class Source:
    def __init__(self, root, config, origin, local, review):
        self.root, self.config, self.origin = root, config, origin
        self.gateway = q.Gateway(config, origin, local, review, SESSIONS.get, source_dir=root)
        self.cut = None

    def read(self, retained):
        return read_committed(self.root, self.config, self.origin, SESSIONS.get, "oms",
                              self.origin.attempt.ref, retained=retained)

    def inspect(self, qa, revision, count):
        """Compare live envelopes to an independent read of the retained source prefix."""
        ticket = self.origin.attempt
        prior = self.cut
        cut = self.read((prior.checkpoint,) if prior else ())
        assert cut.checkpoint.revision == revision and len(cut.callbacks) == count
        if prior:
            assert cut.outcome == prior.outcome and cut.records[:len(prior.records)] == prior.records
            assert cut.callbacks[:len(prior.callbacks)] == prior.callbacks
            if revision == prior.checkpoint.revision:
                assert cut == prior
        counters = self.gateway.counters("oms")
        assert counters == dict(C=1, S=1, calls=("ACCEPTED",))
        assert cut.outcome == self.gateway.lookup("oms", ticket.ref)
        assert cut.outcome.response == cut.callbacks[0]
        assert self.gateway.replay("oms", ticket.ref) == cut.callbacks
        # CANCEL_PENDING is a new callback at the existing MATCH position.
        kinds = ["MARKER"] * 6 + ["OUTCOME", "MATCH", "MATCH", "STATUS", "BARRIER"]
        end = {1: 7, 2: 8, 3: 8, 4: 10, 5: 11}[revision]
        assert [r["kind"] for r in cut.records] == kinds[:end]
        decision = json.loads(self.origin.decision)
        ids = []
        for seq, cb in enumerate(cut.callbacks, 1):
            event = self.gateway.verify_callback("oms", ticket.ref, cb)
            assert event == decode(cb.raw, "ExecutionReport") and cb.position == POSITIONS[seq - 1]
            assert event["causation_id"] == decision["event_id"] == ticket.grant.decision_event
            assert (event["trace_id"], event["correlation_id"]) == (decision["trace_id"], decision["correlation_id"])
            p = event["payload"]
            assert p["intent_id"] == p["client_order_ref"] == ticket.ref
            assert (p["source"], p["source_sequence"]) == (SOURCE, str(seq))
            ids.append((cb.callback_id, event["event_id"], p["report_id"]))
            label = LABELS[seq - 1]
            if label in ("P1", "P2"):
                part = qa["executions"][label]
                assert part["order_alias"] == "I"
                assert (p["event_kind"], p["execution_id"], p["qty_delta"], p["price"], p["fee"]) == (
                    "FILL", part["execution_id"], part["quantity_delta"], part["price"], part["fee"])
                match = cut.records[cb.position - 1]["content"]
                assert match["order"] == cut.outcome.order_id and match["binding"] == asdict(ticket)
                assert match["economics"] == {k: v for k, v in p.items() if k not in ("report_id", "source_sequence")}
            else:
                assert (p["event_kind"], p["status"]) == ("STATUS", label) and "execution_id" not in p
        assert all(len(set(column)) == count for column in zip(*ids, strict=True))
        streams = q.project_source(cut.records, 10)
        outcome, = streams["outcomes"]
        order, = streams["orders"]
        assert outcome == dict(position=7, binding=asdict(ticket), state="ACCEPTED")
        qty = {1: 0, 3: 4, 4: 4, 6: 10}[count]
        assert order == dict(ref=ticket.ref, order=cut.outcome.order_id, cumulative=qty, leaves=10 - qty,
                             status="FILLED" if qty == 10 else "OPEN", status_at=10 if qty == 10 else None)
        assert streams["positions"] == [["SYNTH", qty]]
        assert streams["balances"] == [["USD", f"{1000 - 10 * qty}.00"]]
        q.emit("S24_SOURCE", checkpoint=asdict(cut.checkpoint), ids=ids, order=order, calls=counters,
               accepted_outcome=outcome,
               raw_sha256=[sha256(c.raw).hexdigest() for c in cut.callbacks])
        self.cut = cut
        return streams


def _run(db, ctx, vectors, root, *, boundary=False):
    data = q.INPUT.read_bytes()
    assert sha256(data).hexdigest() == q.CHECKSUM
    qa = json.loads(data)
    scenario, = (s for s in qa["scenarios"] if s["id"] == "S24")
    assert scenario == dict(id="S24", input="I", oracle="filled_parts", actions=[
        "submit", "P1", "request_cancel", "P2", "late_cancel_status", "late_partial_status"])
    assert qa["initial_state"]["positions"] == {"SYNTH": "0"} and not ctx.portfolio.outstanding
    assert (ctx.portfolio.cash_cents, ctx.portfolio.shares, ctx.portfolio.reserved_cents) == (100000, 0, 0)
    database = recovery._database(db)
    recovery._empty(db, root)
    raw, ctx = q.project(qa, ctx, vectors)
    keys = Keys(*(str(uuid4()) for _ in range(4)))
    q.emit("S24_INPUT", fixture=q.CHECKSUM, scenario=scenario, database=database, keys=asdict(keys))
    plan = q.issue(db, raw, ctx, keys)
    attempt = q.claim(db, raw, ctx, plan)
    with store.locked(db, "CALL") as tx:
        source = Source(root, *q.submission(tx, ctx, raw, plan, attempt))
        gateway, ticket = source.gateway, source.origin.attempt
        ref = ticket.ref
        assert gateway.counters("oms") == dict(C=0, S=0, calls=()) and gateway.lookup("oms", ref) is None
        gateway.preflight(ticket.owner, ticket)
        q.check(tx, "H3", ctx, raw, plan, attempt)
        accepted = gateway.submit(ticket.owner, ticket)
        source.inspect(qa, 1, 1)
        assert accepted == source.cut.outcome and accepted.ref == ref
        tx.add("mapping", dict(ref=ref, order=accepted.order_id, position=accepted.position,
                               ack=accepted.response.raw.decode(), callback=accepted.response.callback_id))
        tx.state["status"] = "OPEN"
    opening = qa["initial_state"]["cash"]
    book = q.open_book(db, source, ticket, ctx, raw, plan, opening, parts=True)
    assert q.economics(book.account()) == (1000, 0, 100, 0) and not book.audit()
    prior = q.committed(db, ticket)
    anchor, = db.execute("SELECT revision,fingerprint FROM oms_control").fetchall()
    assert anchor[0] == prior.revision == 5
    report = replace(ctx.session, role=SOURCE, principal="sim1", operation="REPORT")
    assert existing_access(report, "REPORT", SCOPE)

    def unchanged_oms():
        with connect(database[3]) as reader:
            assert recovery._database(reader) == database
            local = q.committed(reader, ticket)
            assert local.facts == prior.facts and local.state == prior.state
            assert local.state["reserved"] == 10000 and local.state["status"] == "OPEN"
            assert "qa03_spend" not in local.facts
            assert reader.execute("SELECT revision,fingerprint FROM oms_control").fetchall() == [anchor]
            recovery._no_dispatch(reader, root / "consumption")

    def match(alias, revision, count):
        part = qa["executions"][alias]
        result = gateway.match("venue", ref, part["execution_id"], int(part["quantity_delta"]), part["price"])
        source.inspect(qa, revision, count)
        assert result == source.cut.callbacks[-2]
        return result

    p1 = match("P1", 2, 3)
    if boundary:
        # P2 must not exist yet. Never substitute S11 or pre-match the remainder.
        t4 = T4(source.origin, plan.binding_hash, report, root, source.config, SESSIONS.get,
                source.cut.checkpoint, opening, "qa-p1", anchor, parts="S24")
        with pytest.raises(HistoryError) as error:
            t4.initialize(db)
        assert error.value.args == ("T4_PART_PLAN",)
        store._idle(db)
        unchanged_oms()
        source.inspect(qa, 2, 3)
        assert not book.audit()
        q.emit("S24_T4_BLOCKED", reason=str(error.value), oms_reserved_cents=10000,
               durable_batches="UNKNOWN", consumption_ack="UNKNOWN")
        return

    first = parts._consume(book, source.cut.callbacks[1], p1, ticket, 1, 2, "BOOKED")
    assert q.economics(first) == (960, 4, 60, 1) and first["status"] == "PARTIAL"
    unchanged_oms()
    assert existing_access(replace(ctx.session, principal="oms", role="RECOVERY", operation="CANCEL"),
                           "CANCEL", SCOPE)
    held = q.wire([first, book.audit()])
    assert gateway.cancel("oms", ref) == "CANCEL_PENDING"
    source.inspect(qa, 3, 4)
    assert q.wire([book.account(), book.audit()]) == held
    unchanged_oms()
    q.emit("S24_PENDING", instance=book.account(), oms_reserved_cents=10000, durable_batches="UNKNOWN")
    p2 = match("P2", 4, 6)
    final = parts._consume(book, source.cut.callbacks[4], p2, ticket, 2, 5, "BOOKED")
    assert q.economics(final) == (900, 10, 0, 2) and final["status"] == "FILLED"
    unchanged_oms()
    assert gateway.finish("venue", ref, "CANCELLED") == "FILLED"
    streams = source.inspect(qa, 4, 6)
    for n, seq in enumerate((4, 3), 3):
        late, = gateway.replay("oms", ref, (seq,))
        source.inspect(qa, 4, 6)
        assert parts._consume(book, source.cut.callbacks[seq - 1], late, ticket, n, seq, "STATUS") == final
        unchanged_oms()
    assert [row["execution_id"] for row in book.audit()] == ["qa-p1", "qa-p2", None, None]
    snapshot = gateway.query("oms", ref, prior.revision)
    assert gateway.complete("oms", ref, snapshot, prior.revision) is True
    assert gateway.reread("oms", ref, snapshot.watermark) == snapshot
    assert source.inspect(qa, 5, 6) == streams and tuple(snapshot.records) == source.cut.records
    assert snapshot.watermark == 11 and source.cut.records[-1]["kind"] == "BARRIER"
    pages = {}
    for page in snapshot.pages:
        rows = pages.setdefault(page["stream"], [])
        assert page["index"] == len(rows)
        rows.extend(page["rows"])
    assert len(pages) == 7 and len(snapshot.pages) == 8 and pages == streams
    oracle = qa["oracles"]["filled_parts"]
    counters = gateway.counters("oms")
    assert counters["C"] == oracle["calls"] == 1
    assert counters["S"] == len(streams["outcomes"]) == oracle["submissions"] == 1
    assert final["batch_count"] == len(streams["fills"]) == oracle["ledger_business_events"] == 2
    assert oracle["releases"] == 0
    assert (oracle["cash"], oracle["position"], oracle["reserved"]) == ("900.00", "10", "0.00")
    assert book.reconcile(scope=SCOPE, source=SOURCE, cash=dict(streams["balances"]),
                          shares=oracle["position"], reserved_usd=oracle["reserved"])
    assert book.account() == final
    unchanged_oms()
    q.emit("S24_INSTANCE_ONLY", fixture=q.CHECKSUM, ticket=asdict(ticket), counters=counters,
           instance=final, oms_reserved_cents=10000, durable_batches="UNKNOWN", consumption_ack="UNKNOWN")


def test_s24_cancel_after_p1(db, ctx, vectors, tmp_path):
    _run(db, ctx, vectors, tmp_path / "S24")


def test_s24_t4_prefix_boundary(db, ctx, vectors, tmp_path):
    _run(db, ctx, vectors, tmp_path / "S24", boundary=True)
