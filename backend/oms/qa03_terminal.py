"""Terminal reconciliation for the isolated QA-03 stock account only."""

from dataclasses import asdict

from backend.core.contracts import SCOPE, decode, digest
from backend.data import outbox
from backend.simulator.proof import QUERY, Snapshot, packet

from . import store
from .market import elapsed, instant, require


def freeze(tx, now, *, rejection=None):
    """QA-03 stores the T2 attempt directly, without the market adapter's value wrapper."""
    state = tx.state
    attempt = tx.get("attempt")
    require(state["status"] in ("ATTEMPTED", "UNKNOWN") and "mapping" not in tx.facts
            and attempt["attempt_id"] == tx.get("consumed_by")
            and digest(attempt) == tx.get("attempt_hash"), "ATTEMPT_MISMATCH")
    start = attempt["claimed_at"]
    require(instant(now) >= instant(state["last_time"] or start), "CLOCK_UNTRUSTED")
    status = "NEEDS_REVIEW" if elapsed(start, now) else "UNKNOWN"
    state.update(frozen=True, since=start, last_time=now, status=status)
    if rejection is not None:
        state["reject_reason"] = rejection
    return tx.outcome(status)


def require_sealed_history(tx, origin, gateway, snapshot, before, current):
    """Ordering gate only. A transport gap is never evidence of a pending source write."""
    ticket = origin.attempt
    origin.bind()
    require(tx.state["frozen"] is True and tx.state["status"] == "UNKNOWN"
            and tx.get("consumed_by") == ticket.attempt_id
            and tx.get("reserve")["reservation_id"] == ticket.reservation_id,
            "RESERVATION_MISMATCH")
    require(type(snapshot) is Snapshot and snapshot.watermark == len(snapshot.records) == 3
            and gateway.complete("oms", ticket.ref, snapshot, tx.revision) is True
            and digest(asdict(snapshot)) == digest(asdict(packet(current.records, 10))),
            "H7_INCOMPLETE")
    require(current.outcome == before.outcome and current.outcome.ref == ticket.ref
            and current.outcome.state == "SEALED_UNACCEPTED"
            and current.outcome.response is current.outcome.order_id is None
            and current.callbacks == before.callbacks == (), "OTHER_ORDER")
    require(before.checkpoint.revision < current.checkpoint.revision
            and [row["position"] for row in before.records] == [2, 3]
            and before.records == current.records[1:]
            and current.records[0]["kind"] == "MARKER", "NO_LATE_COMMIT")


def confirm_rejected(tx, origin, gateway, snapshot, cut):
    """Called inside store.locked after independent source and local prefix checks."""
    ticket = origin.attempt
    _, decision = origin.bind()
    require(type(snapshot) is Snapshot and snapshot.watermark == len(snapshot.records) == 9
            and digest(asdict(snapshot)) == digest(asdict(packet(cut.records, 10))),
            "H7_INCOMPLETE")
    result = cut.outcome
    require(result.state == "ACCEPTED" and result.ref == ticket.ref and result.position == 7
            and result.order_id == "O1" and cut.callbacks == (result.response,)
            and result.response.position == 8, "OTHER_ORDER")
    report = decode(result.response.raw, "ExecutionReport")["payload"]
    require(report["status"] == "REJECTED" and report["reason_code"] == "SIM_REJECT"
            and report["intent_id"] == report["client_order_ref"] == ticket.ref
            and tx.state.get("reject_reason") == report["reason_code"], "OTHER_REJECTION")
    rows = snapshot.records
    binding = asdict(ticket)
    require(len(rows) == 9 and all(row["kind"] == "MARKER" for row in rows[:6])
            and rows[6]["kind"] == "OUTCOME" and rows[6]["identity"] == ticket.ref
            and rows[6]["content"] == dict(binding=binding, state="ACCEPTED")
            and rows[7]["kind"] == "STATUS" and rows[7]["identity"] == result.order_id
            and rows[7]["content"] == dict(binding=binding, status="REJECTED")
            and rows[8]["content"] == dict(binding=binding, revision=tx.revision, query=QUERY),
            "OTHER_BARRIER")
    state = tx.state
    reserve = tx.get("reserve")
    attempt = tx.get("attempt")
    original = tx.get("originals")
    require(not tx.pending and state["status"] == "UNKNOWN" and state["frozen"] is True
            and state["watermark"] == 0 and state["deliveries"] == 0
            and set(tx.facts) == {"originals", "binding", "reserve", "work",
                                 "attempt", "attempt_hash", "consumed_by"}
            and all(list(values) == ["one"] for values in tx.facts.values())
            and original["decision"].encode() == origin.decision
            and original["intent"].encode() == origin.intent
            and original["signal"].encode() == origin.signal
            and attempt["binding_hash"] == tx.get("binding") and digest(attempt) == tx.get("attempt_hash")
            and attempt["attempt_id"] == tx.get("consumed_by") == ticket.attempt_id
            and tx.get("work") == [ticket.ref, ticket.ref, ticket.grant.authorization_id, ticket.reservation_id]
            and reserve["reservation_id"] == ticket.reservation_id and reserve["intent_id"] == ticket.ref
            and type(state["reserved"]) is type(reserve["reserved_cents"]) is int
            and state["reserved"] == reserve["reserved_cents"] == 10000
            and decision["payload"]["reserved_amount"] == "100.00"
            and not outbox.pending(tx.db, SCOPE), "RESERVATION_MISMATCH")
    current = store.committed(tx.db)
    require(current.revision == tx.revision and digest([current.state, current.facts]) == digest([state, tx.facts])
            and gateway.complete("oms", ticket.ref, snapshot, tx.revision) is True, "STALE_CUT")
    tx.add("confirmation", asdict(snapshot), str(snapshot.watermark))
    tx.add("release", dict(reservation_id=ticket.reservation_id, amount_minor=state["reserved"],
                           reason="REJECTED", watermark=snapshot.watermark))
    state.update(status="REJECTED", reserved=0, since=None, watermark=snapshot.watermark)
    return tx.outcome("REJECTED")
