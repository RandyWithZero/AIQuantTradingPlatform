"""Run explicitly in a fresh Ops DB. DATA-01 owns its own migration in the full suite."""

import json
from dataclasses import asdict, replace
from pathlib import Path

from backend.data import outbox
from backend.data.outbox import SCOPE, digest
from backend.oms.store import locked
from backend.risk.dispatch import Attempt, Fence, Lease, recheck
from backend.risk.gate import plan_t1
from backend.risk.model import Intake
from backend.simulator import evidence as sim
from backend.simulator.gateway import Gateway
from tests.risk.conftest import ctx, keys, raw, vectors  # noqa: F401


def test_original_v1_interfaces_in_one_lab(db, raw, ctx, keys):
    """Compatibility witness only. No projection from a v2 order into v1."""
    db.execute(Path("db/migrations/001_simulator.up.sql").read_text())
    order = json.loads(raw)["payload"]
    ref = order["intent_id"]
    lease = Lease("worker1", 1, "2026-01-05T14:30:30.000Z")
    for n in range(3):
        with locked(db, "T1") as tx:
            def originals(column, value):
                rows = db.execute(f"SELECT intent FROM data01.intake WHERE {column}=%s", (value,))
                return tuple(json.dumps(row[0]).encode() for row in rows)

            seen = Intake(SCOPE, originals("idempotency_key", order["idempotency_key"]),
                          originals("intent_id", ref), True)
            proposed = plan_t1(raw, ctx, seen, keys)
            if n:
                assert proposed.replay_id == ref and proposed.issuance is None
                assert outbox.replay(db, SCOPE, json.loads(raw)) == tx.get("decision")
                continue
            plan = proposed
            assert plan.verdict.passed
            decision, grant = json.loads(plan.decision), json.loads(plan.issuance)
            assert outbox.record(db, SCOPE, json.loads(raw), decision, grant, ctx.now)[0]
            tx.add("decision", decision)
            tx.add("issuance", grant)
            tx.add("binding", plan.binding_hash)
            tx.add("reserve", asdict(plan.reservation))
            tx.state.update(reserved=plan.reservation.reserved_cents, status="PENDING",
                            lease=asdict(lease))
    assert list(map(str, outbox.pending(db, SCOPE))) == [ref]
    with locked(db, "RECEIVE") as tx:
        assert outbox.receive(db, SCOPE, ref) == (json.loads(raw), decision, grant)
        tx.add("work", [*SCOPE, ref, keys.authorization_id])
        tx.state["status"] = "READY"
    assert not outbox.pending(db, SCOPE)

    def check(tx, stage, presented):
        receipts = db.execute("SELECT environment, account_id, intent_id::text, authorization_id::text "
                              "FROM data01.inbox").fetchall()
        assert list(map(list, receipts)) == [tx.get("work")] == [[*SCOPE, ref, keys.authorization_id]]
        assert tx.get("decision") == decision and tx.get("issuance") == grant
        assert tx.state["reserved"] == tx.get("reserve")["reserved_cents"] == 10000
        claimed = tx.get("attempt")
        prior = Attempt(**dict(claimed, lease=Lease(**claimed["lease"]))) if claimed else None
        fence = Fence(SCOPE, "RISK", tx.get("binding"), (ref, ref, keys.authorization_id,
                      keys.reservation_id), Lease(**tx.state["lease"]), True, True,
                      tx.get("mapping") is None, tx.state["status"], prior,
                      tx.get("attempt_hash"), tx.get("consumed_by"), not claimed)
        principal, role = ("sim1", "LOCAL_SIM") if stage == "H3" else ("worker1", "EXECUTOR")
        current = replace(ctx, session=replace(ctx.session, operation=stage, principal=principal,
                                               role=role), portfolio=replace(
            ctx.portfolio, reserved_cents=tx.state["reserved"],
            outstanding=(replace(plan.reservation, state=tx.state["status"]),)))
        return recheck(stage, raw, current, plan, fence, presented)

    with locked(db, "T2") as tx:
        assert check(tx, "T2", lease).passed
        attempt = Attempt("00000000-0000-4000-8000-000000000021", tx.get("binding"), lease, ctx.now)
        tx.add("attempt", asdict(attempt))
        tx.add("attempt_hash", digest(asdict(attempt)))
        tx.add("consumed_by", attempt.attempt_id)
        tx.state["status"] = "ATTEMPTED"

    with locked(db, "CALL") as tx:
        assert not check(tx, "CALL", replace(attempt, attempt_id=ref)).passed
        assert check(tx, "CALL", attempt).passed
        g = sim.Grant("synthetic-risk", keys.event_id, digest(decision),
                      keys.authorization_id, 0, 60000, grant["risk_version"])
        ticket = sim.Attempt(sim.DOMAIN, ref, order["idempotency_key"], order["intent_hash"],
                             keys.decision_id, keys.reservation_id, g, attempt.attempt_id,
                             lease.holder, lease.epoch, 30000)
        proof = digest(asdict(ticket))
        origin = sim.Origin(ctx.signal, raw, plan.decision, ticket, digest(asdict(g)), proof,
                            sim.GENERATION)
        local = sim.Local(sim.GENERATION, (ticket,), tx.get("consumed_by"), g, keys.reservation_id,
                          "100.00", (), (ref,), (), (), True)
        review = sim.Review(0, "worker1", 1, 30000, ctx.risk_version, ctx.mandate.policy_hash,
                            proof, 0, 0, 0, True, True, True, False, False, False, False, None, True)
        config = sim.Config(*SCOPE, "synthetic", "in_process", False, False,
                            "SYNTH", "LOCAL_SIM", "USD", 1)
        sessions = {"worker1": (sim.DOMAIN, frozenset({"submit"}), "worker1"),
                    "oms": (sim.DOMAIN, frozenset({"read"}), "oms")}
        gateway = Gateway(config, origin, local, review, sessions.get)
        gateway.preflight("worker1", ticket)
        assert check(tx, "H3", attempt).passed
        accepted = gateway.submit("worker1", ticket)
        assert accepted.state == "ACCEPTED"
        tx.add("mapping", accepted.order_id)
    assert gateway.counters("oms") == {"C": 1, "S": 1, "calls": ("ACCEPTED",)}
    assert gateway.lookup("oms", ref) == accepted
    assert gateway.complete("oms", ref, gateway.query("oms", ref, 1), 1)
