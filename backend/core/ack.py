"""One local consumption ACK for the joint QA-03 simulator. No transport or retry."""

from contextlib import closing
from dataclasses import dataclass, replace
from hashlib import sha256
from threading import Lock

from backend.oms import store

from .parts import verdict
from .t4 import Cursor, T4, _check, _lock


@dataclass(frozen=True)
class ConsumptionAck:
    scope: tuple
    generation: str
    binding: str
    ref: str
    attempt_id: str
    reservation_id: str
    execution_id: str | None
    callback_id: str
    position: int
    raw_sha256: str
    n: int
    intake_xid: int
    operation_id: str
    verdict: str


@dataclass(frozen=True)
class Attempt:
    message: ConsumptionAck
    returned: bool = False
    response: object = None
    # A successful local call cannot establish a durable receiver commit.
    receiver_status: str = "UNKNOWN"


def _message(t4, pending, callback, receipt):
    """Build the wire value from the re-read head. This does not claim or send."""
    ticket = t4.origin.attempt
    return ConsumptionAck(
        ticket.scope, t4.origin.generation, pending.binding, ticket.ref,
        ticket.attempt_id, ticket.reservation_id, receipt["execution_id"], callback.callback_id,
        callback.position, sha256(callback.raw).hexdigest(), pending.received,
        pending.intake_xids[-1], pending.operation_id, receipt["result"])


def _target(db):
    return db.execute("""SELECT current_database(), current_schema(), 't4_control'::regclass::oid,
                                't4_ack_slot'::regclass::oid""").fetchone()


def _claim(connect, expected, target):
    """Commit the single-use slot before calling out. A claim is not a send."""
    n, op = expected.received, expected.operation_id
    with closing(connect()) as db:
        store._idle(db)
        with db.transaction():
            _check(_target(db) == target, "ACK_DATABASE")
            xid = db.execute("SELECT pg_current_xact_id()::text").fetchone()[0]
            rows = db.execute("""
                UPDATE t4_ack_slot s SET claimed_xid=pg_current_xact_id()
                  FROM t4_receipt r, t4_control c
                 WHERE s.n=%s AND s.operation_id=%s AND s.claimed_xid IS NULL
                   AND c.binding=%s AND c.received=s.n AND c.applied=s.n
                   AND r.n=s.n AND r.audit->>'transaction_id'=s.operation_id
                   AND r.xmin=s.xmin
             RETURNING s.claimed_xid::text
            """, (n, op, expected.binding)).fetchall()
            _check(rows == [(xid,)], "ACK_SLOT_UNAVAILABLE")
    return xid


class AckSender:
    """Single invocation. Supply a fresh local lab connection factory and local receiver."""

    def __init__(self, connect, deliver):
        self._connect = connect
        self._deliver = deliver
        self._lock = Lock()
        self._used = False
        self.attempt: Attempt | None = None

    def send(self, t4: T4, pending: Cursor, *, final_checkpoint=None):
        """Use the parent's original intake cursor, never a reconstructed op or verdict."""
        from backend.oms.qa03 import observe

        with self._lock:
            _check(not self._used, "ACK_ALREADY_REQUESTED")
            self._used = True
            connect, deliver = self._connect, self._deliver
        _check(type(t4) is T4 and type(pending) is Cursor and callable(deliver)
               and type(pending.received) is int and type(pending.applied) is int
               and pending.received == pending.applied + 1 and pending.received > 0
               and type(pending.operation_id) is str and pending.operation_id, "ACK_HANDOFF")
        n, op = pending.received, pending.operation_id
        _check(not t4.ledger_only, "ACK_LEDGER_ONLY")
        expected = replace(pending, applied=n)
        with closing(connect()) as guard:
            store._idle(guard)
            with guard.transaction():
                # Keep the account and history stable across both read snapshots
                # and through the local call. No pending writer state is visible.
                _lock(guard)
                target = _target(guard)
                with closing(connect()) as reader:
                    store._idle(reader)
                    _check(reader is not guard and reader.autocommit, "ACK_READER")
                    _check(_target(reader) == target, "ACK_DATABASE")
                    if t4.parts is None:
                        view = observe(reader, t4, expected, final_checkpoint=final_checkpoint)
                    else:
                        # The five-delivery restore verifies the complete OMS spend/audit prefix.
                        view = t4.observe(reader, expected, final_checkpoint=final_checkpoint)
                    store._idle(reader)
                _check(reader.closed, "ACK_READER")
                receipt = view.receipts[n - 1]
                required = (verdict(t4.parts, n) if t4.parts is not None
                            else "BOOKED" if n == 1 else "DUPLICATE")
                _check(view.cursor == expected and len(view.receipts) == n
                       and receipt["received_sequence"] == n and receipt["transaction_id"] == op
                       and receipt["result"] == required,
                       "ACK_DECISION")
                # A lost claim response must stop here. Never infer an attempt
                # from the slot or make the slot reusable after a timeout.
                xid = _claim(connect, expected, target)
                slot = guard.execute("""SELECT operation_id, claimed_xid::text, xmin::text
                                        FROM t4_ack_slot WHERE n=%s FOR UPDATE""", (n,)).fetchall()
                _check(slot == [(op, xid, str(int(xid) & 0xffffffff))], "ACK_CLAIM")
                _, fill, current = t4._restore(guard, expected, readonly=True,
                                               final_checkpoint=final_checkpoint)
                _check(current == view, "ACK_CHANGED")
                message = _message(t4, pending, fill, receipt)
                self.attempt = Attempt(message)
                response = deliver(message)
                self.attempt = Attempt(message, returned=True, response=response)
        return self.attempt
