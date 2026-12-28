"""Terminal reconciliation for the isolated QA-03 stock account only."""

import json
from dataclasses import asdict

from backend.core.contracts import SCOPE, decode, digest
from backend.data import outbox
from backend.risk import dispatch
from backend.risk.model import Verdict
from backend.simulator.evidence import timestamp
from backend.simulator.proof import QUERY, Snapshot, packet

from . import store
from .market import check_lease, elapsed, instant, require


class FreezeUnavailable(RuntimeError):
    """Abort T2 without flushing the control row or a success audit."""


def confirm_expired(tx, raw, issued, plan, live, fence, lease):
    """Only for an independently checked, untouched QA-03 READY under the T2 lock."""
    state, originals = tx.state, tx.get("originals")
    check_lease(lease, live.now)
    require(state["frozen"] is False and live.revoked is False
            and live.mandate == issued.mandate and live.signal == issued.signal
            and live.evidence == issued.evidence and live.now >= issued.mandate.expires_at
            and state["lease"] == asdict(lease) and state["since"] is None
            and state["last_time"] is None and state["watermark"] == state["deliveries"] == 0
            and state["status"] == fence.state == "READY" and tx.revision == 2
            and not tx.pending and set(tx.facts) == {"originals", "binding", "reserve", "work"}
            and all(list(rows) == ["one"] for rows in tx.facts.values())
            and local_indexes(tx.db) == ((), ()) and not outbox.pending(tx.db, SCOPE),
            "UNPROVEN_READY")
    require(originals["intent"].encode() == raw and originals["decision"].encode() == plan.decision
            and originals["issuance"].encode() == plan.issuance
            and originals["signal"].encode() == issued.signal and originals["evidence"].encode() == issued.evidence
            and tx.get("binding") == fence.original_hash and tuple(tx.get("work")) == fence.work
            and digest(tx.get("reserve")) == digest(asdict(plan.reservation))
            and type(state["reserved"]) is int and state["reserved"] == plan.reservation.reserved_cents == 10000
            and live.portfolio.outstanding == (plan.reservation,)
            and live.portfolio.reserved_cents == state["reserved"], "RESERVATION_MISMATCH")
    # A denied recheck short-circuits before the ownership and original checks.
    require(dispatch._owner("T2", live, fence, lease, issued.now)
            and dispatch._original(decode(raw, "OrderIntent"), issued, plan, fence), "WRONG_OWNER")
    verdict = dispatch.recheck("T2", raw, live, plan, fence, lease)
    if live.frozen is None:
        raise FreezeUnavailable(verdict)
    require(live.frozen is False and verdict == Verdict(("AUTH_EXPIRED",)), "OTHER_REFUSAL")
    current = store.committed(tx.db)
    require(current.revision == tx.revision
            and digest([current.state, current.facts]) == digest([state, tx.facts]), "STALE_CUT")
    tx.add("release", dict(reservation_id=plan.reservation.reservation_id, amount_minor=state["reserved"],
                           reason="UNATTEMPTED", watermark=0))
    state.update(status="CLOSED", reserved=0, last_time=live.now)
    tx.outcome("CLOSED")
    return verdict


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


def local_indexes(db):
    """QA-03 has one order. Read order transitions separately from the ref index."""
    orders = db.execute("""
        SELECT seq FROM oms_audit
        WHERE action = 'T3' OR result = 'ACCEPTED'
           OR snapshot #>> '{state,status}' IN ('OPEN','PARTIAL','FILLED')
        ORDER BY seq
    """).fetchall()
    mapped = db.execute("SELECT body->>'ref' FROM oms_fact WHERE kind='mapping' ORDER BY identity").fetchall()
    return tuple(n for n, in orders), tuple(ref for ref, in mapped)


def _sealed_local(tx, origin, opening):
    # No T4 may have started on this new single-account database. No opening
    # balance may be inferred from the venue's empty order or fill streams.
    require(opening.complete is True and opening.scope == SCOPE and opening.currency == "USD"
            and (opening.cash_cents, opening.shares, opening.reserved_cents) == (100000, 0, 0)
            and opening.outstanding == () and tx.db.execute("""
                SELECT to_regclass('t4_control'), to_regclass('t4_inbox'), to_regclass('t4_receipt'),
                       to_regclass('t4_batch'), to_regclass('t4_ack_slot')
            """).fetchone() == (None,) * 5, "LEDGER_CONFLICT")
    t = origin.attempt
    intent, decision = origin.bind()
    attempt, reserve, originals = tx.get("attempt"), tx.get("reserve"), tx.get("originals")
    require(not tx.pending and tx.revision == 4 and tx.state["status"] == "UNKNOWN"
            and tx.state["frozen"] is True and tx.state["watermark"] == tx.state["deliveries"] == 0
            and set(tx.facts) == {"originals", "binding", "reserve", "work",
                                 "attempt", "attempt_hash", "consumed_by"}
            and all(list(rows) == ["one"] for rows in tx.facts.values())
            and originals["intent"].encode() == origin.intent and originals["signal"].encode() == origin.signal
            and originals["decision"].encode() == origin.decision
            and attempt["attempt_id"] == tx.get("consumed_by") == t.attempt_id
            and attempt["claimed_at"] == tx.state["since"] == tx.state["last_time"]
            and attempt["binding_hash"] == tx.get("binding") and digest(attempt) == tx.get("attempt_hash")
            and attempt["lease"] == tx.state["lease"] == dict(holder=t.owner, epoch=t.epoch,
                                                               expires_at=timestamp(t.lease_end))
            and tx.get("work") == [t.ref, t.ref, t.grant.authorization_id, t.reservation_id]
            and reserve["intent_id"] == t.ref and reserve["reservation_id"] == t.reservation_id
            and type(tx.state["reserved"]) is type(reserve["reserved_cents"]) is int
            and tx.state["reserved"] == reserve["reserved_cents"] == 10000
            and decision["payload"]["reserved_amount"] == "100.00"
            and not outbox.pending(tx.db, SCOPE), "RESERVATION_MISMATCH")
    issued, = tx.db.execute("SELECT intent,decision,issuance,issuance_hash FROM data01.inbox "
                            "WHERE environment=%s AND account_id=%s", SCOPE).fetchall()
    grant = issued[2]
    outbox.validate_binding(intent, decision, grant, attempt["claimed_at"])
    require(digest(issued[:2]) == digest([intent, decision])
            and digest(grant) == issued[3] == digest(json.loads(originals["issuance"]))
            and grant["valid_from"] == timestamp(t.grant.valid_from)
            and grant["expires_at"] == timestamp(t.grant.expires)
            and grant["risk_version"] == t.grant.risk_version, "ISSUANCE_MISMATCH")


def confirm_sealed(tx, origin, gateway, snapshot, before, current, opening, orders, mapped):
    """Stage only on locked, independently reread GapCuts from the original call."""
    require_sealed_history(tx, origin, gateway, snapshot, before, current)
    t = origin.attempt
    commits = current.commits
    require(before.checkpoint.revision == 2 and current.checkpoint.revision == 3
            and before.commits == commits[:2] and before.acceptances == current.acceptances == 0
            and [c.phase for c in commits] == ["PENDING", "SEALED_UNACCEPTED", "LATE_MARKER"]
            and len({c.commit_id for c in commits}) == 3
            and all(c.attempt == t and c.pending_id == commits[0].commit_id and not c.callbacks
                    for c in commits)
            and not commits[0].rows and commits[1].rows == before.records
            and commits[2].rows + before.records == current.records
            and current.outcome.position == 2 and current.outcome == gateway.lookup("oms", t.ref)
            and gateway.counters("oms") == dict(C=1, S=0, calls=("UNKNOWN",)), "OTHER_HISTORY")
    expected = dict(outcomes=[dict(position=2, state="SEALED_UNACCEPTED", binding=asdict(t))],
                    orders=[], fills=[], corrections=[], positions=[["SYNTH", 0]],
                    balances=[["USD", "1000.00"]], unsettled=[["USD", "0.00"]])
    require(len(snapshot.pages) == 7 and [p["stream"] for p in snapshot.pages] == list(expected)
            and digest({p["stream"]: p["rows"] for p in snapshot.pages}) == digest(expected),
            "STREAM_MISMATCH")
    _sealed_local(tx, origin, opening)
    locked = store.committed(tx.db)
    require(orders == (), "LOCAL_ORDERS")
    require(mapped is not None, "MAPPED_UNAVAILABLE")
    require(mapped == (), "MAPPED_PRESENT")
    require(local_indexes(tx.db) == (orders, mapped), "LOCAL_CHANGED")
    require(locked.revision == tx.revision
            and digest([locked.state, locked.facts]) == digest([tx.state, tx.facts])
            and gateway.complete("oms", t.ref, snapshot, tx.revision) is True, "STALE_CUT")
    tx.add("confirmation", dict(proof=asdict(snapshot), head=asdict(current.checkpoint),
                                commits=[c.commit_id for c in commits]), "3")
    tx.add("release", dict(reservation_id=t.reservation_id, amount_minor=tx.state["reserved"],
                           reason="SEALED_UNACCEPTED", watermark=3))
    tx.state.update(status="SEALED_UNACCEPTED", reserved=0, since=None, watermark=3)
    return tx.outcome("SEALED_UNACCEPTED")
